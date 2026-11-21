"""Packaged logical owner for one provider process and its descendants."""

from __future__ import annotations

import argparse
import ctypes
import fcntl
import json
import math
import os
import re
import select
import signal
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from .kimi_box import CONTAINMENT_GRACE as KIMI_RELAY_GRACE
from .kimi_box import is_relay_command as is_kimi_relay_command
from .namespace_owner import (
    MalformedControlReceipt,
    ProcessIdentity,
    _atomic_json_write,
    _cleanup_locked_fd,
    _json_loads_with_nesting_cap,
    _pgid_json_integer,
    _positive_json_integer,
    _utc_now,
    acquire_ownership_lock,
    capture_pid_namespace,
    create_control_request,
    iter_control_requests,
    mailbox_guard,
    parse_proc_stat_starttime,
    read_control_receipt,
    transition_owner_episode,
    update_control_receipt,
    write_control_receipt,
)

PR_SET_PDEATHSIG = 1
PR_SET_CHILD_SUBREAPER = 36

# Bounded evidence-preservation grace between SIGTERM and the SIGKILL backstop
# on the timeout/cancel termination path.  SIGTERM is not a synonym for "gone":
# Claude Code documents that it aborts the turn, terminates the process tree of
# a running Bash tool, runs SessionEnd hooks and only then exits 143, and
# finding-20260820-u3go measured that shutdown at 607ms for a legacy one-shot
# and 2862ms for a stream-driver descendant with the configured 1.5s default
# SessionEnd hook budget.  The owner's previous 0.2s wait preempted all of it,
# which is how incident 8dedf9d0 lost its terminal JSON (issue-20260819-c1hm).
#
# The grace buys evidence, not authority: an accepted timeout or cancel has
# already frozen the public outcome, so output flushed inside this window is
# preserved as capture but can never become success.  It stays a small fixed
# number so a provider that ignores SIGTERM cannot hold a deadline open - the
# SIGKILL that follows is unconditional.
DEFAULT_EVIDENCE_PRESERVATION_GRACE_SECONDS = 5.0

_CANONICAL_GENERATION = re.compile(r"[1-9][0-9]*\Z")


def _parse_generation_argument(value: str) -> int:
    if not _CANONICAL_GENERATION.fullmatch(value):
        raise ValueError("generation must be an ASCII decimal integer without sign or leading zero")
    return int(value)


def _resolve_evidence_grace_seconds() -> float:
    """Read SPINDLE_EVIDENCE_GRACE_SECONDS, clamped to [0, DEFAULT].

    Real-subprocess lifecycle tests drive the SIGTERM/SIGKILL escalation
    directly, so they use this override to run it at a short width instead of
    adding whole seconds of wall-clock time per case.  The clamp means the
    override can only shorten that wait, never lengthen it past the production
    ceiling: negative values clamp to zero, while unparseable and non-finite
    values fall back to the shipped default instead of silently letting a
    provider that ignores SIGTERM hold off the SIGKILL backstop indefinitely.
    """
    raw = os.environ.get("SPINDLE_EVIDENCE_GRACE_SECONDS")
    if raw is None:
        return DEFAULT_EVIDENCE_PRESERVATION_GRACE_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_EVIDENCE_PRESERVATION_GRACE_SECONDS
    if not math.isfinite(value):
        return DEFAULT_EVIDENCE_PRESERVATION_GRACE_SECONDS
    return min(max(value, 0.0), DEFAULT_EVIDENCE_PRESERVATION_GRACE_SECONDS)


EVIDENCE_PRESERVATION_GRACE_SECONDS = _resolve_evidence_grace_seconds()

# Bound on the one adopted-child cleanup/reap pass taken after an
# authority-loss disposition, mirroring the production ceiling and test
# override pattern of SPINDLE_EVIDENCE_GRACE_SECONDS.  Both the owner (over
# its own live kernel children, before it exits) and the watchdog (over what
# it adopts afterwards) run that single pass under this bound.  A genuine
# owner crash still gets the watchdog's unbounded retry instead: there the
# store is still authoritative, so containment can be proven true against it.
DEFAULT_CONTAINMENT_BOUND_SECONDS = 3.0


def _resolve_containment_bound_seconds() -> float:
    """Read SPINDLE_CONTAINMENT_BOUND_SECONDS, clamped to [0, DEFAULT].

    Real-subprocess tests drive an ignoring-SIGTERM provider through the
    authority-loss takeover directly, so they use this override to run the
    bounded pass at a short width instead of adding whole seconds of
    wall-clock time per case.  The clamp means the override can only shorten
    the bound, never lengthen it past the production ceiling.
    """
    raw = os.environ.get("SPINDLE_CONTAINMENT_BOUND_SECONDS")
    if raw is None:
        return DEFAULT_CONTAINMENT_BOUND_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_CONTAINMENT_BOUND_SECONDS
    if not math.isfinite(value):
        return DEFAULT_CONTAINMENT_BOUND_SECONDS
    return min(max(value, 0.0), DEFAULT_CONTAINMENT_BOUND_SECONDS)


CONTAINMENT_BOUND_SECONDS = _resolve_containment_bound_seconds()

# Longest the steady-state owner loop idles between its polled checks while the
# provider runs: mailbox requests, the wall deadline and terminal output.  The
# provider pidfd and the watchdog lease end the idle wait at once, so provider
# exit and watchdog loss are not delayed by it.  ``--poll-interval`` stays the
# short retry cadence for transient conditions (an unreadable lock, a moved
# episode revision); spending it as the idle cadence woke an owner fifty times
# a second for the whole life of every spool (issue-20260830-i7q8).  Polling
# remains the authority for the mailbox (DECISIONS item 13); this only bounds
# how late a request or deadline is noticed.
STEADY_STATE_POLL_SECONDS = 0.1


def _capture_signature(path: Path):
    """Stat facts that change whenever an append-only capture gains bytes.

    A missing file has the stable signature None, as it reads the same as
    before.  Any other stat failure returns a fresh object that equals nothing,
    so the caller falls through to a real read and keeps its error behavior.
    """
    try:
        info = os.stat(path)
    except FileNotFoundError:
        return None
    except OSError:
        return object()
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


# Outcomes of one attempt to durably settle a pre-provider failure.
# ``published`` is durable.  ``retry`` is the recoverable case - an unreadable
# ownership pathname, or an episode revision another actor moved between this
# owner's read and its transition - where the next attempt can still succeed.
# ``unsettleable`` means the episode has moved somewhere this generation can
# never legally transition from again, so retrying would only hold the
# reservation open forever without ever publishing anything.
SETTLEMENT_PUBLISHED = "published"
SETTLEMENT_RETRY = "retry"
SETTLEMENT_UNSETTLEABLE = "unsettleable"

DESCENDANTS_SETTLED = "settled"
DESCENDANTS_SURVIVED = "survived"
DESCENDANTS_UNPROVEN = "unproven"

# The only episode rejection a retry can clear.  Every other rejection
# (stale_generation, illegal_transition, illegal_actor, missing_facts,
# contradictory_facts, unknown_episode_format) is fixed for this generation:
# the owner re-reads the episode before each attempt, so a rejection that does
# not turn on the revision it read will be returned identically forever.
RECOVERABLE_EPISODE_REJECTIONS = frozenset({"stale_revision"})

# The process return code for converging on an episode this generation can no
# longer settle.  It is disjoint from the deadline (124), watchdog-loss (125),
# authority-loss (126) and spawn-failure (127) convergences so a reader of the
# process exit status can tell them apart.
EPISODE_UNSETTLEABLE_EXIT_CODE = 123

# Written to the owner's private disposition pipe (``--disposition-fd``) so the
# watchdog can classify an authority-loss exit without inferring it from the
# exit code, which stays free for ordinary provider/owner outcomes.  The exact
# bytes never leave this process pair, so the value only has to be distinct
# from an empty read.
AUTHORITY_LOST_DISPOSITION = b"authority-lost\n"

# The process return code for an authority-loss convergence.  The watchdog
# never branches on this value - classification comes solely from the
# disposition pipe - so it exists only for readable process exit status; any
# value in 0-255 would be equally correct.
AUTHORITY_LOST_EXIT_CODE = 126


class AuthorityLost(Exception):
    """In-memory-only signal that this process's ownership claim is dead.

    Raised by ``_verify_lock`` once it proves the recorded lock pathname is
    missing or bound to a different device/inode.  The condition never
    re-derives from the filesystem after that: ``LogicalOwner._authority_lost``
    latches so a later restore of the original inode cannot clear it.
    """


def _close_spawn_local(resource, *, authority_lost_active: bool) -> None:
    """Close a pre-provider local resource without masking AuthorityLost."""
    try:
        resource.close()
    except OSError:
        if authority_lost_active:
            return
        raise


def _prctl(option: int, value: int) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(option, value, 0, 0, 0) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _set_subreaper() -> None:
    if sys.platform.startswith("linux"):
        _prctl(PR_SET_CHILD_SUBREAPER, 1)


def _provider_preexec(expected_parent: int, disable_pdeathsig: bool):
    def prepare() -> None:
        if not sys.platform.startswith("linux") or disable_pdeathsig:
            return
        _prctl(PR_SET_PDEATHSIG, signal.SIGKILL)
        if os.getppid() != expected_parent:
            os._exit(125)

    return prepare


def _starttime(pid: int) -> str:
    return parse_proc_stat_starttime((Path("/proc") / str(pid) / "stat").read_text())


def _settlement_outcome_for(rejection: Optional[str]) -> str:
    """Classify one rejected episode transition as retryable or terminal."""
    if rejection in RECOVERABLE_EPISODE_REJECTIONS:
        return SETTLEMENT_RETRY
    return SETTLEMENT_UNSETTLEABLE


class Checkpoints:
    def __init__(self, fd: Optional[int], pause_name: Optional[str], generation: int):
        self.socket = socket.socket(fileno=fd) if fd is not None else None
        self.pause_name = pause_name
        self.generation = generation

    def reach(self, name: str, provider_pid: Optional[int] = None) -> None:
        if self.socket is None or name != self.pause_name:
            return
        message = {
            "name": name,
            "owner_pid": os.getpid(),
            "owner_generation": self.generation,
            "provider_pid": provider_pid,
        }
        self.socket.sendall((json.dumps(message, sort_keys=True) + "\n").encode())
        response = b""
        while not response.endswith(b"\n"):
            chunk = self.socket.recv(4096)
            if not chunk:
                raise RuntimeError(f"checkpoint controller closed at {name}")
            response += chunk
        if response.strip() != b"continue":
            raise RuntimeError(f"unexpected checkpoint response at {name}: {response!r}")


class OwnerClock:
    def __init__(self, fd: Optional[int]):
        self.socket = socket.socket(fileno=fd) if fd is not None else None

    def monotonic(self) -> float:
        if self.socket is None:
            return time.monotonic()
        self.socket.sendall(b"now\n")
        response = b""
        while not response.endswith(b"\n"):
            chunk = self.socket.recv(4096)
            if not chunk:
                raise RuntimeError("controlled clock closed")
            response += chunk
        return float(response.strip())


class LogicalOwner:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.store = Path(args.store).resolve()
        self.spool_id = args.spool_id
        self.store.mkdir(parents=True, exist_ok=True)
        self.lock_path = self.store / f"{self.spool_id}.process-owner"
        self.owner_identity_path = self.store / f"{self.spool_id}.owner-identity"
        self.process_identity_path = self.store / f"{self.spool_id}.process-identity"
        self.owner_exit_path = self.store / f"{self.spool_id}.owner-exit"
        self.spool_path = self.store / f"{self.spool_id}.json"
        self.spool_lock_path = self.store / f"{self.spool_id}.lock"
        self.stdout_path = self.store / f"{self.spool_id}.stdout"
        self.stderr_path = self.store / f"{self.spool_id}.stderr"
        self.exit_path = self.store / f"{self.spool_id}.exit"
        self.lock = None
        self.provider: Optional[subprocess.Popen] = None
        self.provider_pidfd: Optional[int] = None
        self.provider_pgid: Optional[int] = None
        self.provider_birth: Optional[str] = None
        self.control: Optional[socket.socket] = None
        self.generation = args.generation
        self.checkpoints = Checkpoints(args.checkpoint_fd, args.pause_checkpoint, self.generation)
        self.clock = OwnerClock(args.clock_fd)
        self.adopted_reaped = 0
        self.wall_deadline_at: Optional[str] = args.deadline
        self.episode_mode = False
        self._reported_malformed_receipts: set[str] = set()
        self._authority_lost = False

    def _watchdog_alive(self) -> bool:
        """Whether the mandatory containment parent still holds its lease FD."""
        fd = getattr(self.args, "watchdog_fd", None)
        if fd is None:
            return True
        poller = select.poll()
        poller.register(fd, select.POLLIN | select.POLLHUP | select.POLLERR)
        return not bool(poller.poll(0))

    def _deadline_expired(self) -> bool:
        return getattr(self, "wall_deadline_at", None) is not None and self._remaining_wall_budget() <= 0

    def _watchdog_loss_facts(self, *, provider_exit_code: Optional[int]) -> tuple[dict, dict, dict]:
        observed_at = _utc_now()
        cleanup = {
            "outcome": "watchdog_parent_lost_contained",
            "provider_reaped": True,
            "adopted_children_reaped": self.adopted_reaped,
            "child_exit_observed_at": observed_at,
            "provider_exit_code": provider_exit_code,
        }
        containment = {
            "contained": True,
            "adopted_children_reaped": self.adopted_reaped,
            "observed_at": observed_at,
        }
        failure = {
            "kind": "watchdog_parent_loss",
            "detail": "logical owner detected containment watchdog exit",
            "observed_at": observed_at,
        }
        return cleanup, containment, failure

    def _abort_for_watchdog_loss_before_binding(self) -> None:
        episode = self._read_spool().get("owner_episode") or {}
        if not self.episode_mode or episode.get("phase") != "reserved":
            return
        _cleanup, _containment, failure = self._watchdog_loss_facts(provider_exit_code=None)
        transition_owner_episode(
            self.store,
            self.spool_id,
            actor="owner",
            destination="aborted",
            generation=self.generation,
            expected_revision=episode.get("revision"),
            facts={"failure": failure},
        )

    def _settle_deadline_expiry_before_binding(self) -> None:
        observed_at = _utc_now()
        failure = {
            "kind": "deadline_expired_before_provider_start",
            "detail": "inherited deadline expired before logical owner binding",
            "observed_at": observed_at,
        }
        if self.episode_mode:
            episode = self._read_spool().get("owner_episode") or {}
            result = transition_owner_episode(
                self.store,
                self.spool_id,
                actor="owner",
                destination="aborted",
                generation=self.generation,
                expected_revision=episode.get("revision"),
                facts={"failure": failure},
            )
            if not result.accepted:
                return
        else:
            lifecycle = {
                **(self._read_spool().get("lifecycle") or {}),
                "ownership_state": "released",
                "transport_state": "reaped",
                "normalized_terminal_kind": "timeout",
            }
            updates = {
                "status": "timeout",
                "error": f"Timeout after {self._read_spool().get('timeout')}s",
                "error_kind": "deadline_expired_before_provider_start",
                "completed_at": observed_at,
                "lifecycle": lifecycle,
            }
            self._update_spool(**updates)
        _atomic_json_write(
            self.owner_exit_path,
            {
                "owner_pid": os.getpid(),
                "owner_generation": self.generation,
                "provider_pid": None,
                "provider_exit_code": None,
                "provider_reaped": True,
                "adopted_children_reaped": 0,
                "cleanup_outcome": "deadline_expired_before_provider_start",
                "observed_at": observed_at,
            },
        )

    def _settle_deadline_expiry_after_binding(self) -> str:
        """Prove a bound generation timed out without ever starting a provider.

        Returns one of the SETTLEMENT_* outcomes.  The caller retries only the
        recoverable one; an unsettleable episode has to converge instead of
        being retried forever under a held reservation (finding-20260821-a01s).
        """
        if not self._verify_lock():
            return SETTLEMENT_RETRY
        observed_at = _utc_now()
        cleanup = {
            "outcome": "deadline_expired_before_provider_start",
            "provider_reaped": True,
            "adopted_children_reaped": 0,
            "child_exit_observed_at": observed_at,
            "provider_exit_code": None,
        }
        failure = {
            "kind": "deadline_expired_before_provider_start",
            "detail": "inherited deadline expired after logical owner binding and before provider start",
            "observed_at": observed_at,
        }
        if self.episode_mode:
            settled = self._transition_owner_episode_locked(
                destination="cleanup_proven",
                facts={
                    "containment": {
                        "contained": True,
                        "adopted_children_reaped": 0,
                        "observed_at": observed_at,
                    },
                    "cleanup": cleanup,
                    "failure": failure,
                },
            )
            if not settled.accepted:
                return _settlement_outcome_for(settled.rejection)
        else:
            spool = self._read_spool()
            lifecycle = {
                **(spool.get("lifecycle") or {}),
                "ownership_state": "held",
                "transport_state": "reaped",
                "normalized_terminal_kind": "timeout",
            }
            self._update_spool(
                status="timeout",
                error=f"Timeout after {spool.get('timeout')}s",
                error_kind="deadline_expired_before_provider_start",
                completed_at=observed_at,
                lifecycle=lifecycle,
            )
        self._await_verified_authority()
        self._atomic_json_write_after_authority_proof(
            self.owner_exit_path,
            {
                "owner_pid": os.getpid(),
                "owner_generation": self.generation,
                "provider_pid": None,
                "provider_exit_code": None,
                "provider_reaped": True,
                "adopted_children_reaped": 0,
                "cleanup_outcome": cleanup["outcome"],
                "observed_at": observed_at,
            },
        )
        return SETTLEMENT_PUBLISHED

    def _settle_provider_spawn_failure(self, error: OSError) -> str:
        """Publish a bound episode that never transferred provider custody.

        Returns one of the SETTLEMENT_* outcomes, so a recoverable store makes
        the caller retry rather than turning a transient sighting into an owner
        crash on top of the spawn failure (finding-20260821-o0h1).
        """
        if not self._verify_lock():
            return SETTLEMENT_RETRY
        observed_at = _utc_now()
        detail = f"provider spawn failed: {error}"
        cleanup = {
            "outcome": "provider_spawn_failed",
            "provider_reaped": True,
            "adopted_children_reaped": 0,
            "child_exit_observed_at": observed_at,
            "provider_exit_code": None,
        }
        failure = {
            "kind": "provider_spawn_failure",
            "detail": detail,
            "observed_at": observed_at,
        }
        if self.episode_mode:
            settled = self._transition_owner_episode_locked(
                destination="cleanup_proven",
                facts={
                    "containment": {
                        "contained": True,
                        "adopted_children_reaped": 0,
                        "observed_at": observed_at,
                    },
                    "cleanup": cleanup,
                    "failure": failure,
                },
            )
            if not settled.accepted:
                return _settlement_outcome_for(settled.rejection)
        else:
            lifecycle = {
                **(self._read_spool().get("lifecycle") or {}),
                "ownership_state": "held",
                "transport_state": "reaped",
                "normalized_terminal_kind": "failed",
            }
            self._update_spool(
                status="error",
                error=detail,
                error_kind="provider_spawn_failure",
                completed_at=observed_at,
                lifecycle=lifecycle,
            )
        self._await_verified_authority()
        self._atomic_json_write_after_authority_proof(
            self.owner_exit_path,
            {
                "owner_pid": os.getpid(),
                "owner_generation": self.generation,
                "provider_pid": None,
                "provider_exit_code": None,
                "provider_reaped": True,
                "adopted_children_reaped": 0,
                "cleanup_outcome": cleanup["outcome"],
                "observed_at": observed_at,
            },
        )
        return SETTLEMENT_PUBLISHED

    def _contain_after_watchdog_loss(self) -> bool:
        """Take over containment, publish proof, and leave no live descendants."""
        returncode = None
        if self.provider is not None:
            stopped = False
            if is_kimi_relay_command(getattr(self.args, "command", [])):
                if not self._signal_provider_group(signal.SIGTERM):
                    return False
                stopped = self._wait_provider(KIMI_RELAY_GRACE)
            if not stopped and not self._signal_provider_group(signal.SIGKILL):
                return False
            returncode = self._finish_provider()
            if returncode is None:
                return False
        while self._settle_descendants(force=True) != DESCENDANTS_SETTLED:
            if not self._verify_lock():
                return False
            time.sleep(self.args.poll_interval)
        provider_exit_code = None if returncode is None else 128 - returncode if returncode < 0 else returncode
        cleanup, containment, failure = self._watchdog_loss_facts(provider_exit_code=provider_exit_code)
        if not self._verify_lock():
            return False
        if self.episode_mode:
            result = self._transition_owner_episode_locked(
                destination="cleanup_proven",
                facts={"cleanup": cleanup, "containment": containment, "failure": failure},
            )
            if not result.accepted:
                return False
            self._await_verified_authority()
        evidence = {
            "owner_pid": os.getpid(),
            "owner_generation": self.generation,
            "provider_pid": self.provider.pid if self.provider else None,
            "provider_exit_code": provider_exit_code,
            "provider_reaped": True,
            "adopted_children_reaped": self.adopted_reaped,
            "cleanup_outcome": cleanup["outcome"],
            "watchdog_parent_lost": True,
            "observed_at": cleanup["child_exit_observed_at"],
        }
        self._atomic_json_write_after_authority_proof(self.owner_exit_path, evidence)
        self.checkpoints.reach("watchdog_loss_cleanup_proven", self.provider.pid if self.provider else None)
        return True

    def _contain_after_watchdog_loss_until_proven(self) -> None:
        """Never abandon the owner role after its watchdog lease is lost."""
        while not self._contain_after_watchdog_loss():
            time.sleep(self.args.poll_interval)

    def _await_launch_barrier(self) -> bool:
        fd = self.args.launch_barrier_fd
        if fd is None:
            return True
        try:
            return bool(os.read(fd, 3))
        finally:
            os.close(fd)
            self.args.launch_barrier_fd = None

    def _read_spool(self) -> dict:
        try:
            value = _json_loads_with_nesting_cap(self.spool_path.read_text())
        except (FileNotFoundError, RecursionError, ValueError):
            value = None
        if isinstance(value, dict):
            return value
        return {"id": self.spool_id, "status": "pending", "created_at": _utc_now()}

    def _write_spool_unlocked(self, spool: dict) -> None:
        _atomic_json_write(self.spool_path, spool)

    def _atomic_json_write_after_authority_proof(self, path: Path, value: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(value, stream, sort_keys=True, separators=(",", ":"))
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            self._await_verified_authority()
            os.replace(temporary, path)
            directory_fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass

    def _has_open_owner_lock(self) -> bool:
        lock = getattr(self, "lock", None)
        return lock is not None and getattr(lock, "fd", -1) >= 0

    @contextmanager
    def _spool_record_guard(self, *, create_missing: bool = False):
        """Join the launcher's compatibility record lock when it exists."""
        try:
            flags = os.O_RDWR
            if create_missing:
                self.spool_lock_path.parent.mkdir(parents=True, exist_ok=True)
                flags |= os.O_CREAT | getattr(os, "O_CLOEXEC", 0)
            fd = os.open(self.spool_lock_path, flags, 0o600)
        except FileNotFoundError:
            # Direct primitive users have no legacy record-lock sidecar.  The
            # owner must not introduce a new ``*.lock`` artifact which an old
            # store sweep can enumerate; public launch always creates this
            # historical lock before releasing the owner barrier.
            yield False
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            if self._has_open_owner_lock():
                self._await_verified_authority(record_unreadable=False, restore_lifecycle=False)
            yield True
        finally:
            _cleanup_locked_fd(fd)

    def _transition_owner_episode_locked(self, *, destination: str, facts: dict):
        """Publish a post-binding owner episode transition under one proof.

        When the compatibility record lock exists, the authority proof and the
        episode CAS both happen while that exact lock is held.  Direct primitive
        users may not have a legacy sidecar; in that case the transition keeps
        its own guard instead of pretending the record is already locked.
        """
        if not self._has_open_owner_lock():
            raise RuntimeError("post-binding owner episode transition requires an open owner lock")
        with self._spool_record_guard(create_missing=True) as record_locked:
            episode = self._read_spool().get("owner_episode") or {}
            self._await_verified_authority(record_unreadable=False, restore_lifecycle=False)
            return transition_owner_episode(
                self.store,
                self.spool_id,
                actor="owner",
                destination=destination,
                generation=self.generation,
                expected_revision=episode.get("revision"),
                facts=facts,
                record_locked=record_locked,
            )

    def _update_spool(self, **values) -> dict:
        with self._spool_record_guard():
            spool = self._read_spool()
            spool.update(values)
            self._write_spool_unlocked(spool)
            return spool

    def _set_lifecycle(self, **values) -> dict:
        with self._spool_record_guard():
            spool = self._read_spool()
            lifecycle = dict(spool.get("lifecycle") or {})
            lifecycle.update(values)
            spool["lifecycle"] = lifecycle
            self._write_spool_unlocked(spool)
            return spool

    def _allocate_generation(self) -> None:
        if self.episode_mode:
            return
        try:
            encoded = self.owner_identity_path.read_text()
        except OSError:
            previous = 0
        else:
            try:
                previous = ProcessIdentity.from_dict(_json_loads_with_nesting_cap(encoded)).owner_generation
            except (RecursionError, TypeError, ValueError) as exc:
                raise ValueError("malformed owner identity prevents generation allocation") from exc
        self.generation = _positive_json_integer(self.generation, "logical owner generation")
        if self.generation <= previous:
            self.generation = previous + 1
            self.checkpoints.generation = self.generation

    def _ensure_wall_deadline(self) -> None:
        """Persist one UTC deadline and reuse it across owner recovery."""
        episode = self._read_spool().get("owner_episode") or {}
        if episode:
            self.wall_deadline_at = episode.get("deadline")
            return
        if self.args.timeout is None:
            return
        with self._spool_record_guard():
            spool = self._read_spool()
            deadline = spool.get("wall_deadline_at") or self.wall_deadline_at
            if deadline is None:
                deadline = (datetime.now(timezone.utc) + timedelta(seconds=self.args.timeout)).isoformat()
            self.wall_deadline_at = deadline
            if spool.get("wall_deadline_at") != deadline:
                spool["wall_deadline_at"] = deadline
                self._write_spool_unlocked(spool)

    def _remaining_wall_budget(self) -> Optional[float]:
        if not self.wall_deadline_at:
            return None
        try:
            deadline = datetime.fromisoformat(self.wall_deadline_at)
        except (TypeError, ValueError):
            return 0.0
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=timezone.utc)
        return max(0.0, (deadline.astimezone(timezone.utc) - datetime.now(timezone.utc)).total_seconds())

    def _terminal_output_state(self) -> tuple[bool, bool, Optional[datetime]]:
        """Recognize terminal output, its durable write time, and linger state."""
        import spindle

        if not all(hasattr(self, name) for name in ("spool_path", "stdout_path", "stderr_path")):
            return False, False, None
        spool = self._read_spool()
        if (spool.get("harness") or "claude-code").lower() not in {"claude-code", "gemini"}:
            return False, False, None
        output_path = self._complete_output_path(spool)
        if output_path is None:
            return False, False, None
        try:
            filesystem_written = datetime.fromtimestamp(output_path.stat().st_mtime, timezone.utc)
        except OSError:
            return False, False, None
        detected_raw = spool.get("output_complete_detected_at")
        written_raw = spool.get("output_complete_written_at")
        try:
            detected = datetime.fromisoformat(detected_raw) if detected_raw else None
        except (TypeError, ValueError):
            detected = None
        try:
            written = datetime.fromisoformat(written_raw) if written_raw else None
        except (TypeError, ValueError):
            written = None
        now = datetime.now(timezone.utc)
        updates = {}
        if detected is None:
            detected = now
            updates["output_complete_detected_at"] = detected.isoformat()
        if written is None:
            written = filesystem_written
            updates["output_complete_written_at"] = written.isoformat()
        if updates:
            self.checkpoints.reach(
                "terminal_output_before_timestamp_update",
                self.provider.pid if self.provider else None,
            )
            if not self._verify_lock():
                return False, False, None
            self._update_spool(**updates)
        if detected.tzinfo is None:
            detected = detected.replace(tzinfo=timezone.utc)
        if written.tzinfo is None:
            written = written.replace(tzinfo=timezone.utc)
        shutdown_due = (
            now - detected.astimezone(timezone.utc)
        ).total_seconds() >= spindle.OUTPUT_COMPLETION_GRACE_SECONDS
        return True, shutdown_due, written.astimezone(timezone.utc)

    def _complete_output_path(self, spool: dict) -> Optional[Path]:
        """Ask the shared terminal-output scan again only when a capture changed.

        ``_spool_complete_output_path`` reads and parses the whole capture, and
        the steady-state loop asks every interval, so an idle owner's cost grew
        with its capture: a 5 MB Claude stream took 40 ms a scan on this box,
        at fifty scans a second (issue-20260830-i7q8).  The answer depends only
        on the harness, the Claude protocol and the bytes of the captures the
        scan reads (stdout, plus stderr for Gemini alone), which providers only
        append to, so an unchanged stat signature reuses the previous answer.
        Signatures are taken before the scan reads: a write that lands during
        the scan changes the next signature, which forces another scan rather
        than trusting a stale one.  An answer from a failed read is never
        cached, so a transient read error is retried on the next pass.

        Blind spot, accepted because providers append: a rewrite that keeps a
        capture's size and lands in the same timestamp tick as the previous
        signature (mtime and ctime are only as fine as the kernel's coarse
        clock, a jiffy on 5.4) leaves the signature unchanged, so its bytes
        are not seen until the capture next changes.
        """
        import spindle

        key = (
            spool.get("harness"),
            spool.get("claude_protocol"),
            _capture_signature(self.stdout_path),
            _capture_signature(self.stderr_path) if spindle._spool_terminal_output_reads_stderr(spool) else None,
        )
        previous = getattr(self, "_output_scan", None)
        if previous is not None and previous[0] == key:
            return previous[1]
        output_path, read_failed = spindle._spool_terminal_output_scan(spool, self.stdout_path, self.stderr_path)
        self._output_scan = None if read_failed else (key, output_path)
        return output_path

    def _terminal_output_precedes_timeout(self, request, written_at: Optional[datetime]) -> bool:
        """Whether terminal evidence was durably written before this timeout."""
        return self._terminal_output_precedes_boundary(written_at, request.deadline or request.requested_at)

    def _terminal_output_precedes_deadline(self, written_at: Optional[datetime]) -> bool:
        """Whether terminal evidence predates the episode's absolute deadline."""
        if self.wall_deadline_at is None:
            # Legacy timeout episodes may have only a monotonic budget. Preserve
            # their prior completed-output precedence; new reservations always
            # carry the absolute deadline needed for exact ordering.
            return written_at is not None
        return self._terminal_output_precedes_boundary(written_at, self.wall_deadline_at)

    @staticmethod
    def _terminal_output_precedes_boundary(written_at: Optional[datetime], boundary_raw: Optional[str]) -> bool:
        if written_at is None:
            return False
        try:
            boundary = datetime.fromisoformat(boundary_raw)
        except (TypeError, ValueError):
            return False
        if boundary.tzinfo is None:
            boundary = boundary.replace(tzinfo=timezone.utc)
        return written_at <= boundary.astimezone(timezone.utc)

    def _reject_timeout_for_terminal_output(self, request) -> bool:
        """Durably settle a timeout that lost to pre-deadline terminal output."""
        with mailbox_guard(self.store, self.spool_id):
            if not self._verify_lock():
                return False
            write_control_receipt(
                self.store,
                self.spool_id,
                request,
                current_generation=self.generation,
                accepted=False,
                rejection_outcome="rejected_terminal",
            )
        return True

    def _publish_owner_identity(self) -> ProcessIdentity:
        namespace = capture_pid_namespace()
        identity = ProcessIdentity(
            pid=os.getpid(),
            birth_token=_starttime(os.getpid()),
            namespace=namespace,
            owner_generation=self.generation,
            child_pgid=None,
            lock_device=self.lock.device,
            lock_inode=self.lock.inode,
            lock_created=True,
        )
        if self.episode_mode:
            result = self._transition_owner_episode_locked(
                destination="lock_bound",
                facts={
                    "owner": {
                        "pid": identity.pid,
                        "birth_token": identity.birth_token,
                        "namespace": identity.namespace.to_dict(),
                    },
                    "lock": {"device": self.lock.device, "inode": self.lock.inode},
                },
            )
            if not result.accepted:
                raise RuntimeError(f"owner lock binding rejected: {result.rejection}")
            self.checkpoints.reach("owner_episode_lock_bound")
        self._await_verified_authority()
        _atomic_json_write(self.owner_identity_path, identity.to_dict())
        self.checkpoints.reach("owner_identity_mirror_published")
        self._await_verified_authority()
        (self.store / f"{self.spool_id}.journal-guard").touch(exist_ok=True)
        self.checkpoints.reach("owner_journal_guard_published")
        self._await_verified_authority()
        (self.store / f"{self.spool_id}.control-mailbox").mkdir(exist_ok=True)
        return identity

    def _note_unreadable_ownership(self) -> None:
        """Record a recoverable sighting without letting it become a crash.

        The marker is a diagnostic, not the classification.  When the store
        directory itself is what denies access, the very write that would
        record the sighting fails too - and an unreadable store must stay
        recoverable rather than escaping as an owner crash.
        """
        try:
            self._set_lifecycle(ownership_state="unreadable")
        except OSError:
            pass

    def _verify_lock(self, *, record_unreadable: bool = True, restore_lifecycle: bool = True) -> bool:
        """Prove the exact recorded inode is still bound to the lock pathname.

        Identity is proven from stat alone - the held descriptor's device and
        inode against the pathname's - because that is the only evidence that
        distinguishes the two outcomes.  An access check cannot: a replacement
        inode whose mode denies this user reads exactly like a permission
        problem on our own file, so asking about permission first would file a
        provable replacement under the recoverable case (finding-20260821-vbbc)
        and, when a directory component denies search, escape as a crash.

        A proven-missing or proven-different pathname is permanent: it means
        some other actor already replaced this reservation, so it latches
        ``_authority_lost`` and raises instead of returning False.  Once
        latched, this never re-touches the filesystem or the store again -
        that is what makes the loss irreversible even if the original inode
        is later restored.  Anything that leaves identity unproven (an
        unsearchable directory, an I/O error) stays the recoverable case: it
        returns False and records the sighting, unchanged from before.  So
        does a mode change on our own proven inode, which only makes the store
        unserviceable until it is repaired.
        """
        if self._authority_lost:
            raise AuthorityLost()
        if not self._has_open_owner_lock():
            return False
        try:
            descriptor = os.fstat(self.lock.fd)
        except OSError:
            # The held descriptor is this process's own state; failing to read
            # it proves nothing about who holds the pathname.
            if record_unreadable:
                self._note_unreadable_ownership()
            return False
        try:
            pathname = os.stat(self.lock_path)
        except FileNotFoundError:
            self._authority_lost = True
            raise AuthorityLost()
        except OSError:
            if record_unreadable:
                self._note_unreadable_ownership()
            return False
        exact = (descriptor.st_dev, descriptor.st_ino) == (pathname.st_dev, pathname.st_ino)
        if not exact:
            self._authority_lost = True
            raise AuthorityLost()
        if not os.access(self.lock_path, os.R_OK | os.W_OK):
            if record_unreadable:
                self._note_unreadable_ownership()
            return False
        if restore_lifecycle:
            try:
                lifecycle = self._read_spool().get("lifecycle") or {}
                if lifecycle.get("ownership_state") in {"unreadable", "identity_mismatch"}:
                    self._set_lifecycle(ownership_state="held")
            except OSError:
                pass
        return True

    def _await_verified_authority(
        self,
        *,
        record_unreadable: bool = True,
        restore_lifecycle: bool = True,
    ) -> None:
        """Block until this reservation is provably still ours.

        A proven loss raises ``AuthorityLost``; an unreadable pathname is the
        recoverable case and keeps waiting, exactly as the main owner loop
        does.  Use this immediately before publishing shared state so a stale
        owner cannot write over the reservation that replaced it.
        """
        if record_unreadable and restore_lifecycle:
            while not self._verify_lock():
                time.sleep(self.args.poll_interval)
        else:
            while not self._verify_lock(record_unreadable=record_unreadable, restore_lifecycle=restore_lifecycle):
                time.sleep(self.args.poll_interval)

    def _finalize_authority_lost(self) -> int:
        """Converge after the irreversible latch without acting as owner.

        Past this point nothing may touch the shared store: no write, no
        guard acquisition, no request acceptance, no reopen of the ownership
        pathname, and no signal sent by this process's recorded PID/PGID
        (that bookkeeping is exactly what is no longer trusted).  Only local
        cleanup is safe: one bounded custody pass over the children the kernel
        still says are this process's own, closing descriptors, and reporting
        the disposition to the watchdog so it can take a second bounded pass
        over anything left behind.

        The owner takes that pass itself rather than leaving it all to the
        watchdog, because the watchdog may be gone too: PDEATHSIG is optional
        and a lost containment parent adopts nothing, so a combined loss would
        otherwise strand the provider and its setsid descendants
        (finding-20260821-ikzy).  The disposition is reported first, before any
        of this fallible local work, so the watchdog classifies the exit
        correctly even if the cleanup below does not finish.
        """
        disposition_fd = getattr(self.args, "disposition_fd", None)
        if disposition_fd is not None:
            try:
                os.write(disposition_fd, AUTHORITY_LOST_DISPOSITION)
            except OSError:
                pass
            try:
                os.close(disposition_fd)
            except OSError:
                pass
            self.args.disposition_fd = None
        self._contain_own_children(CONTAINMENT_BOUND_SECONDS)
        if self.provider_pidfd is not None:
            try:
                os.close(self.provider_pidfd)
            except OSError:
                pass
            self.provider_pidfd = None
        if self.control is not None:
            try:
                self.control.close()
            except OSError:
                pass
            self.control = None
        if self.lock is not None:
            try:
                self.lock.close()
            except OSError:
                pass
        if getattr(self.args, "watchdog_fd", None) is not None:
            try:
                os.close(self.args.watchdog_fd)
            except OSError:
                pass
            self.args.watchdog_fd = None
        return AUTHORITY_LOST_EXIT_CODE

    def _spawn_provider(
        self,
        *,
        started: Optional[float] = None,
        monotonic_budget: Optional[float] = None,
    ) -> Optional[int]:
        owner_end, child_end = socket.socketpair()
        owner_end.set_inheritable(False)
        child_end.set_inheritable(True)
        provider_env = os.environ.copy()
        provider_env.pop("_SPINDLE_STORE_SUPERVISOR", None)
        provider_env["SPINDLE_PROVIDER_CONTROL_FD"] = str(child_end.fileno())
        provider_env["SPINDLE_OWNER_STORE"] = str(self.store)
        provider_env["SPINDLE_OWNER_SPOOL_ID"] = self.spool_id
        stdin_stream = open(self.args.stdin_path, "r") if self.args.stdin_path else subprocess.DEVNULL
        spawn_error = None
        try:
            self.checkpoints.reach("before_provider_start_checks")
            # Reverify immediately before the first shared capture-file
            # mutation and the child start under this reservation.  A
            # permanent loss here raises AuthorityLost, which unwinds through
            # this method's own resource-closing ``finally`` below without
            # truncating captures or calling Popen.  A False return is the
            # recoverable unreadable case, so keep waiting as the main owner
            # loop does.  Watchdog loss and inherited deadlines still win
            # while we wait.
            while True:
                if not self._watchdog_alive():
                    self._contain_after_watchdog_loss_until_proven()
                    return 125
                monotonic_expired = (
                    started is not None
                    and monotonic_budget is not None
                    and self.clock.monotonic() - started >= monotonic_budget
                )
                if self._deadline_expired() or monotonic_expired:
                    settlement = self._settle_deadline_expiry_after_binding()
                    if settlement == SETTLEMENT_RETRY:
                        time.sleep(self.args.poll_interval)
                        continue
                    if settlement == SETTLEMENT_PUBLISHED:
                        return 124
                    return EPISODE_UNSETTLEABLE_EXIT_CODE
                if self._verify_lock():
                    break
                time.sleep(self.args.poll_interval)
            with open(self.stdout_path, "w") as stdout, open(self.stderr_path, "w") as stderr:
                self.checkpoints.reach("captures_open_before_provider_start")
                while not self._verify_lock():
                    time.sleep(self.args.poll_interval)
                try:
                    self.provider = subprocess.Popen(
                        self.args.command,
                        cwd=self.args.cwd,
                        env=provider_env,
                        stdin=stdin_stream,
                        stdout=stdout,
                        stderr=stderr,
                        start_new_session=True,
                        pass_fds=(child_end.fileno(),),
                        preexec_fn=_provider_preexec(os.getpid(), self.args.disable_pdeathsig),
                    )
                except OSError as exc:
                    spawn_error = exc
        finally:
            authority_lost_active = isinstance(sys.exc_info()[1], AuthorityLost)
            _close_spawn_local(child_end, authority_lost_active=authority_lost_active)
            if stdin_stream is not subprocess.DEVNULL:
                _close_spawn_local(stdin_stream, authority_lost_active=authority_lost_active)
            if self.provider is None:
                _close_spawn_local(owner_end, authority_lost_active=authority_lost_active)
        if spawn_error is not None:
            # A recoverable store must not turn a spawn failure into an owner
            # crash on top of it: keep retrying the settlement while the only
            # thing blocking it is an unreadable pathname or a revision another
            # actor just moved.  A proven authority loss raises out of the
            # verification inside, and an unsettleable episode converges here.
            while True:
                settlement = self._settle_provider_spawn_failure(spawn_error)
                if settlement != SETTLEMENT_RETRY:
                    break
                time.sleep(self.args.poll_interval)
            if settlement == SETTLEMENT_PUBLISHED:
                return 127
            return EPISODE_UNSETTLEABLE_EXIT_CODE
        self.control = owner_end
        self.control.setblocking(False)
        try:
            self.provider_pgid = _pgid_json_integer(os.getpgid(self.provider.pid), "observed provider process group")
        except (OSError, ValueError) as exc:
            # Popen proves this process is our child, but a failed/invalid PGID
            # observation gives no authority to signal a process group.  Use
            # only live kernel parentage for one bounded containment pass; the
            # packaged watchdog takes custody of anything left when this
            # exceptional owner exit reparents it.
            self.provider_pgid = None
            try:
                self.control.close()
            except OSError:
                pass
            self.control = None
            self._contain_own_children(CONTAINMENT_BOUND_SECONDS)
            raise RuntimeError("provider process group could not be verified") from exc
        self.provider_birth = _starttime(self.provider.pid)
        # The packaged watchdog is already the primary containment parent.
        # This checkpoint exercises owner death in the narrow interval before
        # the remaining provider identity/pidfd publication completes.
        self.checkpoints.reach("provider_forked_before_containment_armed", self.provider.pid)
        try:
            self.provider_pidfd = os.pidfd_open(self.provider.pid)
        except (AttributeError, OSError):
            self.provider_pidfd = None
        # Everything below publishes shared state, and the reservation can be
        # replaced in the window the checkpoint above stands for: the pre-Popen
        # proof is already stale here.  Reverify before each publication so a
        # stale owner can never overwrite the process-identity, episode, spool
        # record or readiness handshake of the generation that replaced it
        # (finding-20260821-ac82).
        self._await_verified_authority()
        process_identity = {
            "owner_pid": os.getpid(),
            "owner_generation": self.generation,
            "owner_namespace": capture_pid_namespace().to_dict(),
            "provider_pid": self.provider.pid,
            "provider_pgid": self.provider_pgid,
            "provider_birth_token": self.provider_birth,
            "provider_pidfd_acquired": self.provider_pidfd is not None,
            "lock_device": self.lock.device,
            "lock_inode": self.lock.inode,
        }
        _atomic_json_write(self.process_identity_path, process_identity)
        self.checkpoints.reach("process_identity_published", self.provider.pid)
        if self.episode_mode:
            accepted = self._transition_owner_episode_locked(
                destination="accepted",
                facts={
                    "provider": {
                        "pid": self.provider.pid,
                        "pgid": self.provider_pgid,
                        "birth_token": self.provider_birth,
                        "namespace": capture_pid_namespace().to_dict(),
                    },
                    "provider_custody": {
                        "pidfd_acquired": self.provider_pidfd is not None,
                        "containment": "watchdog",
                        "published_at": _utc_now(),
                    },
                },
            )
            if not accepted.accepted:
                raise RuntimeError(f"provider acceptance rejected: {accepted.rejection}")
        self._await_verified_authority()
        with self._spool_record_guard():
            spool = self._read_spool()
            spool.update(
                {
                    "status": "running",
                    "pid": os.getpid(),
                    "owner_pid": os.getpid(),
                    "provider_pid": self.provider.pid,
                    "provider_process_group_id": self.provider_pgid,
                    "owner_generation": self.generation,
                    "process_start_time": _starttime(os.getpid()),
                    "lifecycle": {
                        **(spool.get("lifecycle") or {}),
                        "ownership_state": "held",
                        "transport_state": "connected",
                    },
                }
            )
            self._write_spool_unlocked(spool)
        if self.args.ready_fd is not None:
            self._await_verified_authority()
            ready = {
                "owner_pid": os.getpid(),
                "provider_pid": self.provider.pid,
                "provider_pgid": self.provider_pgid,
                "owner_generation": self.generation,
                "lock_device": self.lock.device,
                "lock_inode": self.lock.inode,
            }
            os.write(self.args.ready_fd, (json.dumps(ready, sort_keys=True) + "\n").encode())
            os.close(self.args.ready_fd)
            self.args.ready_fd = None
        # A checkpoint named provider_ready is a test-only causal boundary: do
        # not report it before the launched program has executed far enough to
        # publish its first output (or has already exited).  Waiting on the
        # pidfd keeps this deterministic without adding a production delay.
        if self.checkpoints.socket is not None and self.checkpoints.pause_name == "provider_ready":
            deadline = time.monotonic() + 2.0
            readiness_poller = None
            if self.provider_pidfd is not None:
                readiness_poller = select.poll()
                readiness_poller.register(self.provider_pidfd, select.POLLIN | select.POLLHUP | select.POLLERR)
            while time.monotonic() < deadline:
                try:
                    if self.stdout_path.stat().st_size:
                        break
                except OSError:
                    pass
                if self._provider_exited():
                    break
                if readiness_poller is not None:
                    readiness_poller.poll(10)
                else:
                    time.sleep(0.01)
        self.checkpoints.reach("provider_ready", self.provider.pid)
        return None

    def _provider_exited(self) -> bool:
        if self.provider is None:
            return True
        if self.provider_pidfd is not None:
            poller = select.poll()
            poller.register(self.provider_pidfd, select.POLLIN | select.POLLHUP | select.POLLERR)
            if poller.poll(0):
                self.provider.poll()
        return self.provider.poll() is not None

    def _wait_provider(self, seconds: float) -> bool:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self._provider_exited():
                return True
            time.sleep(0.01)
        return self._provider_exited()

    def _drain_reapable(self) -> int:
        reaped = 0
        while True:
            try:
                pid, _status = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                break
            if pid == 0:
                break
            reaped += 1
        self.adopted_reaped += reaped
        return reaped

    def _reap_exited_adopted_children(self) -> int:
        """Reap adopted descendants that already exited, never the provider.

        Any process below the provider whose parent exits first reparents to
        this subreaper, as a command does when the shell that started it
        (``cmd &``) exits before it.  Only the exit paths used to wait for
        them, so a long spool kept each one as a zombie until it ended (117
        under one owner in issue-20261103-13yg).  ``waitid(WNOWAIT)`` names an
        exited child without
        consuming it: anything but the provider is reaped by its exact PID,
        while the provider's status stays for Popen, which would read a stolen
        one as ECHILD and report exit 0.  An exited provider ends the pass; the
        natural-exit path reaps it next and then drains the rest.

        While the provider is unreaped it pins its own PID and process group,
        so reaping other group members here cannot free the PGID that
        ``_signal_provider_group`` signals.
        """
        if self.provider is None or not hasattr(os, "waitid"):
            return 0
        reaped = 0
        while True:
            try:
                exited = os.waitid(os.P_ALL, 0, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            except ChildProcessError:
                break
            if exited is None or exited.si_pid == self.provider.pid:
                break
            try:
                pid, _status = os.waitpid(exited.si_pid, os.WNOHANG)
            except ChildProcessError:
                break
            if pid == 0:
                break
            reaped += 1
        self.adopted_reaped += reaped
        return reaped

    def _idle_until_next_check(self) -> None:
        """Reap exited adoptees, then idle until there is something to check.

        The provider pidfd and the watchdog lease end the wait as soon as the
        provider exits or the watchdog goes, which is what the loop's next pass
        acts on; otherwise it returns after STEADY_STATE_POLL_SECONDS for the
        polled checks.  With neither descriptor available this is a plain sleep
        of that length.
        """
        self._reap_exited_adopted_children()
        poller = select.poll()
        for fd in (self.provider_pidfd, getattr(self.args, "watchdog_fd", None)):
            if fd is not None:
                poller.register(fd, select.POLLIN | select.POLLHUP | select.POLLERR)
        poller.poll(STEADY_STATE_POLL_SECONDS * 1000)

    def _direct_children(self) -> list[int]:
        path = Path(f"/proc/self/task/{os.getpid()}/children")
        try:
            return [int(value) for value in path.read_text().split()]
        except (FileNotFoundError, OSError, ValueError):
            return []

    def _contain_own_children(self, bound: float) -> bool:
        """Take one bounded SIGKILL/reap pass over this process's own children.

        Custody comes only from ``/proc/self/task/<pid>/children``, which the
        kernel answers for the parent relationship that exists right now.  A
        PID it lists is a child this process has not reaped, so it cannot have
        been recycled onto some other program - nothing here depends on the
        persisted provider PID or PGID that an authority-loss latch
        invalidates, and nothing here writes to the shared store.

        A descendant that reparents onto this subreaper mid-pass (a setsid
        grandchild whose parent was just killed) appears in a later scan, so
        the pass only concludes after consecutive empty scans.  It is one
        bounded attempt: it reports whether it finished, and the caller exits
        either way.
        """
        deadline = time.monotonic() + bound
        empty_scans = 0
        while time.monotonic() < deadline:
            self._drain_reapable()
            children = self._direct_children()
            if not children:
                empty_scans += 1
                if empty_scans >= 3:
                    return True
                time.sleep(0.01)
                continue
            empty_scans = 0
            for pid in children:
                try:
                    os.kill(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
            time.sleep(0.01)
        self._drain_reapable()
        return not self._direct_children()

    def _settle_descendants(self, *, force: bool, grace: Optional[float] = None) -> str:
        """Reap adopted descendants, then SIGKILL whatever is still running.

        ``grace`` is the soft wait before that unconditional escalation.  It
        defaults to the containment widths used where there is no evidence left
        to preserve - a natural exit, or a watchdog-loss takeover that has
        already SIGKILLed the provider group.  The termination path passes
        EVIDENCE_PRESERVATION_GRACE_SECONDS instead, because under the stream
        driver the wrapper exits within milliseconds of SIGTERM and the real
        Claude process is a same-group descendant this owner has adopted.
        """
        deadline = time.monotonic() + (grace if grace is not None else (0.2 if force else 0.5))
        while time.monotonic() < deadline:
            self._drain_reapable()
            children = [pid for pid in self._direct_children() if self.provider is None or pid != self.provider.pid]
            if not children:
                return DESCENDANTS_SETTLED
            time.sleep(0.01)
        children = [pid for pid in self._direct_children() if self.provider is None or pid != self.provider.pid]
        if children and not self._verify_lock():
            return DESCENDANTS_UNPROVEN
        for pid in children:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            self._drain_reapable()
            children = [pid for pid in self._direct_children() if self.provider is None or pid != self.provider.pid]
            if not children:
                return DESCENDANTS_SETTLED
            time.sleep(0.01)
        return DESCENDANTS_SETTLED if not children else DESCENDANTS_SURVIVED

    def _send_provider_cancel(self) -> bool:
        if self.control is None:
            return False
        try:
            self.control.sendall(b'{"type":"cancel"}\n')
        except OSError:
            return False
        readable, _, _ = select.select([self.control], [], [], 0.2)
        if not readable:
            return False
        try:
            return b"ack" in self.control.recv(4096)
        except OSError:
            return False

    def _signal_provider_group(self, sig: int) -> bool:
        if not self._verify_lock():
            return False
        if self.provider_pgid is None:
            return True
        if self.provider is not None and self.provider.poll() is None:
            try:
                if _starttime(self.provider.pid) != self.provider_birth:
                    raise RuntimeError("provider PID identity changed before signal")
            except FileNotFoundError:
                return True
        try:
            os.killpg(self.provider_pgid, sig)
        except ProcessLookupError:
            pass
        return True

    def _finish_provider(self) -> Optional[int]:
        if self.provider is None:
            return 127
        try:
            return self.provider.wait(timeout=1)
        except subprocess.TimeoutExpired:
            if not self._signal_provider_group(signal.SIGKILL):
                return None
            try:
                return self.provider.wait(timeout=1)
            except subprocess.TimeoutExpired:
                return None

    def _write_exit_evidence(self, returncode: int, *, cleanup_outcome: str) -> bool:
        legacy_code = 128 - returncode if returncode < 0 else returncode
        if not self._verify_lock():
            return False
        self._atomic_json_write_after_authority_proof(
            self.owner_exit_path,
            {
                "owner_pid": os.getpid(),
                "owner_generation": self.generation,
                "provider_pid": self.provider.pid if self.provider else None,
                "provider_exit_code": legacy_code,
                "provider_reaped": True,
                "adopted_children_reaped": self.adopted_reaped,
                "cleanup_outcome": cleanup_outcome,
                "observed_at": _utc_now(),
            },
        )
        self.checkpoints.reach(
            "owner_exit_sidecar_published_before_exit_file", self.provider.pid if self.provider else None
        )
        temporary = self.exit_path.with_name(f".{self.exit_path.name}.{os.getpid()}.tmp")
        with open(temporary, "w") as stream:
            stream.write(f"{legacy_code}\n")
            stream.flush()
            os.fsync(stream.fileno())
        try:
            if not self._verify_lock():
                temporary.unlink(missing_ok=True)
                return False
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        os.replace(temporary, self.exit_path)
        directory_fd = os.open(self.store, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        return True

    def _next_current_request(self):
        """Return the next current-generation request and reject stale siblings."""
        with mailbox_guard(self.store, self.spool_id):
            for request in iter_control_requests(self.store, self.spool_id):
                if self._receipt_exists_or_is_malformed(request.request_id):
                    continue
                if request.owner_generation != self.generation:
                    if not self._verify_lock():
                        return None
                    write_control_receipt(
                        self.store,
                        self.spool_id,
                        request,
                        current_generation=self.generation,
                        accepted=False,
                    )
                    continue
                return request
        return None

    def _settle_other_requests_unlocked(
        self,
        accepted_request_id: Optional[str],
        *,
        rejection_outcome: str = "rejected_superseded",
    ) -> bool:
        """Give every durable non-winning request its generation-scoped receipt."""
        if not self._verify_lock():
            return False
        for request in iter_control_requests(self.store, self.spool_id):
            if request.request_id == accepted_request_id:
                continue
            if self._receipt_exists_or_is_malformed(request.request_id):
                continue
            write_control_receipt(
                self.store,
                self.spool_id,
                request,
                current_generation=self.generation,
                accepted=False,
                rejection_outcome=rejection_outcome,
            )
        return True

    def _receipt_exists_or_is_malformed(self, request_id: str) -> bool:
        """Preserve an unreadable receipt while allowing independent siblings."""
        try:
            return read_control_receipt(self.store, self.spool_id, request_id) is not None
        except MalformedControlReceipt as exc:
            if request_id not in self._reported_malformed_receipts:
                print(f"Spindle owner: {exc}", file=sys.stderr, flush=True)
                self._reported_malformed_receipts.add(request_id)
            return True

    def _settle_other_requests(self, accepted_request_id: str) -> bool:
        with mailbox_guard(self.store, self.spool_id):
            return self._settle_other_requests_unlocked(accepted_request_id)

    def _handle_request(self, request) -> int:
        self.checkpoints.reach("control_observed_before_ack", self.provider.pid)
        with mailbox_guard(self.store, self.spool_id):
            self.checkpoints.reach("control_mailbox_guard_acquired_before_ack", self.provider.pid)
            if not self._verify_lock():
                return -2
            receipt = write_control_receipt(
                self.store,
                self.spool_id,
                request,
                current_generation=self.generation,
                accepted=True,
            )
            if not self._settle_other_requests_unlocked(request.request_id):
                return -2
            if self.episode_mode:
                accepted = self._transition_owner_episode_locked(
                    destination="accepted",
                    facts={
                        "winning_request": {
                            "request_id": request.request_id,
                            "kind": request.kind,
                            "desired_terminal_kind": request.desired_terminal_kind,
                        },
                        "acknowledgement": {"acknowledged_at": receipt.owner_acknowledged_at},
                    },
                )
                if not accepted.accepted:
                    return -2
        if receipt.owner_acknowledged_at is None:
            return -1
        if not self._verify_lock():
            return -2
        self._set_lifecycle(public_stop_state="stopping", desired_terminal_kind=request.desired_terminal_kind)
        self.checkpoints.reach("control_ack_durable", self.provider.pid)
        if not self._verify_lock():
            return -2
        attempted_at = _utc_now()
        acknowledged = self._send_provider_cancel()
        if not self._verify_lock():
            return -2
        update_control_receipt(
            self.store,
            self.spool_id,
            request.request_id,
            provider_cancel_attempted_at=attempted_at,
            provider_acknowledged_at=_utc_now() if acknowledged else None,
        )
        forced_started = None
        forced_completed = None
        if not self._wait_provider(0.25):
            forced_started = _utc_now()
            if not self._verify_lock():
                return -2
            update_control_receipt(
                self.store,
                self.spool_id,
                request.request_id,
                forced_cleanup_started_at=forced_started,
            )
            if not self._signal_provider_group(signal.SIGTERM):
                return -2
            if not self._wait_provider(EVIDENCE_PRESERVATION_GRACE_SECONDS):
                self.checkpoints.reach("after_term_before_kill", self.provider.pid)
                if not self._signal_provider_group(signal.SIGKILL):
                    return -2
        returncode = self._finish_provider()
        if returncode is None:
            return -2
        # Only the first settlement carries the evidence grace.  Anything still
        # running after that has already had both its window and its SIGKILL, so
        # retries fall back to the containment width instead of re-granting a
        # full grace before every re-escalation.
        descendant_outcome = self._settle_descendants(force=True, grace=EVIDENCE_PRESERVATION_GRACE_SECONDS)
        while descendant_outcome != DESCENDANTS_SETTLED:
            if descendant_outcome == DESCENDANTS_UNPROVEN:
                return -2
            if forced_started is None:
                forced_started = _utc_now()
            if not self._verify_lock():
                return -2
            update_control_receipt(
                self.store,
                self.spool_id,
                request.request_id,
                forced_cleanup_started_at=forced_started,
                forced_cleanup_completed_at=None,
                child_exit_observed_at=None,
                cleanup_outcome="descendants_survived",
            )
            time.sleep(self.args.poll_interval)
            descendant_outcome = self._settle_descendants(force=True)
        if forced_started is not None:
            forced_completed = _utc_now()
        child_exit = _utc_now()
        if not self._verify_lock():
            return -2
        update_control_receipt(
            self.store,
            self.spool_id,
            request.request_id,
            terminal_observed_at=child_exit if acknowledged else None,
            forced_cleanup_started_at=forced_started,
            forced_cleanup_completed_at=forced_completed,
            child_exit_observed_at=child_exit,
            cleanup_outcome="cleaned",
        )
        self.checkpoints.reach("cleanup_receipt_child_exit_durable", self.provider.pid)
        if not self._settle_other_requests(request.request_id):
            return -2
        if not self._write_exit_evidence(returncode, cleanup_outcome="stopped"):
            return -2
        if self.episode_mode:
            cleaned = self._transition_owner_episode_locked(
                destination="cleanup_proven",
                facts={
                    "cleanup": {
                        "outcome": "stopped",
                        "provider_reaped": True,
                        "adopted_children_reaped": self.adopted_reaped,
                        "child_exit_observed_at": child_exit,
                        "provider_exit_code": 128 - returncode if returncode < 0 else returncode,
                    }
                },
            )
            if not cleaned.accepted:
                return -2
        self.checkpoints.reach("cleanup_receipt_durable", self.provider.pid)
        self.checkpoints.reach("before_terminal_publish", self.provider.pid)
        if not self._verify_lock():
            return -2
        if not self.episode_mode:
            with self._spool_record_guard():
                spool = self._read_spool()
                lifecycle = dict(spool.get("lifecycle") or {})
                lifecycle.update(
                    {
                        "public_stop_state": None,
                        "transport_state": "reaped",
                        "normalized_terminal_kind": request.desired_terminal_kind,
                        "ownership_state": "held",
                    }
                )
                spool["lifecycle"] = lifecycle
                spool["status"] = "timeout" if request.desired_terminal_kind == "timeout" else "error"
                spool["error"] = (
                    f"Timeout after {spool.get('timeout')}s" if spool["status"] == "timeout" else "Cancelled"
                )
                spool["completed_at"] = _utc_now()
                self._write_spool_unlocked(spool)
        if not self._settle_other_requests(request.request_id):
            return -2
        return 0

    def run(self) -> int:
        try:
            return self._run()
        except AuthorityLost:
            return self._finalize_authority_lost()

    def _run(self) -> int:
        if not self._await_launch_barrier():
            return 125
        self.episode_mode = (
            isinstance(self._read_spool().get("owner_episode"), dict) if hasattr(self, "spool_path") else False
        )
        if not self._watchdog_alive():
            self._abort_for_watchdog_loss_before_binding()
            return 125
        if self._deadline_expired():
            self._settle_deadline_expiry_before_binding()
            return 124
        _set_subreaper()
        self.lock = acquire_ownership_lock(self.lock_path)
        self._allocate_generation()
        self.checkpoints.reach("ownership_lock_acquired_before_wall_deadline")
        self._await_verified_authority()
        self._ensure_wall_deadline()
        self.checkpoints.reach("identity_lock_acquired")
        self._publish_owner_identity()
        self.checkpoints.reach("identity_published")
        # Establish the timeout epoch before publishing provider readiness.
        # Callers may advance an injected clock as soon as readiness is
        # visible; sampling the epoch afterward would move the deadline by
        # that advance and leave the owner waiting forever at a frozen clock.
        started = self.clock.monotonic()
        remaining_wall_budget = self._remaining_wall_budget()
        monotonic_budget = self.args.timeout
        if monotonic_budget is not None and remaining_wall_budget is not None:
            monotonic_budget = min(float(self.args.timeout), remaining_wall_budget)
        if not self._watchdog_alive():
            self._contain_after_watchdog_loss_until_proven()
            return 125
        prestart_result = self._spawn_provider(started=started, monotonic_budget=monotonic_budget)
        if prestart_result is not None:
            self.checkpoints.reach("before_lock_release")
            self._verify_lock()
            self.lock.close()
            if getattr(self.args, "watchdog_fd", None) is not None:
                os.close(self.args.watchdog_fd)
                self.args.watchdog_fd = None
            return prestart_result
        accepted_request = None
        natural_exit_settled = False
        natural_cleanup = None
        result = 0
        try:
            while True:
                if not self._verify_lock():
                    time.sleep(self.args.poll_interval)
                    continue
                if not self._watchdog_alive():
                    self._contain_after_watchdog_loss_until_proven()
                    result = 125
                    break
                terminal_output, shutdown_due, terminal_written_at = self._terminal_output_state()
                if accepted_request is None:
                    accepted_request = self._next_current_request()
                terminal_precedes_deadline = terminal_output and self._terminal_output_precedes_deadline(
                    terminal_written_at
                )
                if accepted_request is None and self.args.timeout is not None and not terminal_precedes_deadline:
                    if self.clock.monotonic() - started >= monotonic_budget:
                        # Close the output/deadline observation race in favor of
                        # an already durable terminal protocol record.
                        terminal_output, shutdown_due, terminal_written_at = self._terminal_output_state()
                        if not (terminal_output and self._terminal_output_precedes_deadline(terminal_written_at)):
                            self.checkpoints.reach("before_owner_timeout_request_create", self.provider.pid)
                            if not self._verify_lock():
                                time.sleep(self.args.poll_interval)
                                continue
                            accepted_request = create_control_request(
                                self.store,
                                self.spool_id,
                                "timeout",
                                self.generation,
                                "logical-owner",
                                observer_namespace=capture_pid_namespace(),
                                reason="durable wall deadline elapsed",
                                deadline=self.wall_deadline_at,
                            )
                if accepted_request is not None and accepted_request.kind == "timeout":
                    # A supervisor may publish while the owner is between its
                    # output check and mailbox read. Recheck before accepting;
                    # only evidence written by the request's deadline wins.
                    terminal_output, shutdown_due, terminal_written_at = self._terminal_output_state()
                    if terminal_output and self._terminal_output_precedes_timeout(
                        accepted_request, terminal_written_at
                    ):
                        if not self._reject_timeout_for_terminal_output(accepted_request):
                            time.sleep(self.args.poll_interval)
                            continue
                        accepted_request = None
                if accepted_request is not None:
                    result = self._handle_request(accepted_request)
                    if result >= 0:
                        break
                    accepted_request = None
                if shutdown_due and not self._provider_exited():
                    if not self._signal_provider_group(signal.SIGTERM):
                        time.sleep(self.args.poll_interval)
                        continue
                    if not self._wait_provider(0.25) and not self._signal_provider_group(signal.SIGKILL):
                        time.sleep(self.args.poll_interval)
                        continue
                if self._provider_exited():
                    returncode = self._finish_provider()
                    descendant_outcome = self._settle_descendants(force=False)
                    if descendant_outcome == DESCENDANTS_UNPROVEN:
                        time.sleep(self.args.poll_interval)
                        continue
                    if descendant_outcome == DESCENDANTS_SURVIVED:
                        self._set_lifecycle(cleanup_outcome="descendants_survived")
                        time.sleep(self.args.poll_interval)
                        continue
                    if returncode is None or not self._write_exit_evidence(returncode, cleanup_outcome="natural_exit"):
                        time.sleep(self.args.poll_interval)
                        continue
                    if self.episode_mode:
                        natural_cleanup = {
                            "outcome": "natural_exit",
                            "provider_reaped": True,
                            "adopted_children_reaped": self.adopted_reaped,
                            "child_exit_observed_at": _utc_now(),
                            "provider_exit_code": 128 - returncode if returncode < 0 else returncode,
                        }
                    self.checkpoints.reach("natural_exit_evidence_published", self.provider.pid)
                    natural_exit_settled = True
                    result = returncode
                    break
                self._idle_until_next_check()
        finally:
            # These closes run while an AuthorityLost may be unwinding through
            # this block.  An OSError raised here would replace that exception,
            # so ``run()`` would never reach the finalizer, the disposition
            # would never be reported, and the watchdog would read the escaping
            # error as an owner crash and publish crash evidence over a
            # reservation this process no longer owns (finding-20260821-g7i0).
            # Closing a local descriptor is not worth any of that.
            if self.provider_pidfd is not None:
                try:
                    os.close(self.provider_pidfd)
                except OSError:
                    pass
                self.provider_pidfd = None
            if self.control is not None:
                try:
                    self.control.close()
                except OSError:
                    pass
                self.control = None
            # An authority-loss latch set anywhere above must not let this
            # block acquire the mailbox guard or write anything: both are
            # forbidden once the claim is proven dead.  Local resource
            # closing (lock, watchdog fd) still happens, but through
            # ``_finalize_authority_lost`` in ``run()`` once this exception
            # finishes unwinding past here, not through the guarded path
            # below.
            if not self._authority_lost:
                self._await_verified_authority()
                with mailbox_guard(self.store, self.spool_id):
                    self.checkpoints.reach("final_mailbox_guard_acquired", self.provider.pid if self.provider else None)
                    self._await_verified_authority()
                    if self.episode_mode and natural_cleanup is not None:
                        cleaned = self._transition_owner_episode_locked(
                            destination="cleanup_proven",
                            facts={"cleanup": natural_cleanup},
                        )
                        if not cleaned.accepted:
                            result = -2
                    self._await_verified_authority()
                    if accepted_request is not None:
                        self._settle_other_requests_unlocked(accepted_request.request_id)
                    elif natural_exit_settled:
                        self._settle_other_requests_unlocked(None, rejection_outcome="rejected_terminal")
                    self.checkpoints.reach("before_lock_release", self.provider.pid if self.provider else None)
                    self._verify_lock()
                    self.lock.close()
                if getattr(self.args, "watchdog_fd", None) is not None:
                    os.close(self.args.watchdog_fd)
                    self.args.watchdog_fd = None
        return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--store", required=True)
    parser.add_argument("--spool-id", required=True)
    parser.add_argument("--generation", type=_parse_generation_argument, default=1)
    parser.add_argument("--ready-fd", type=int)
    parser.add_argument("--launch-barrier-fd", type=int)
    parser.add_argument("--checkpoint-fd", type=int)
    parser.add_argument("--pause-checkpoint")
    parser.add_argument("--clock-fd", type=int)
    parser.add_argument("--watchdog-fd", type=int)
    parser.add_argument("--disposition-fd", type=int)
    parser.add_argument("--timeout", type=float)
    parser.add_argument("--deadline")
    parser.add_argument("--poll-interval", type=float, default=0.02)
    parser.add_argument("--cwd", default=os.getcwd())
    parser.add_argument("--stdin-path")
    parser.add_argument("--disable-pdeathsig", action="store_true")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.command and args.command[0] == "--":
        args.command = args.command[1:]
    if not args.command:
        raise SystemExit("provider command is required after --")
    return LogicalOwner(args).run()


if __name__ == "__main__":
    raise SystemExit(main())
