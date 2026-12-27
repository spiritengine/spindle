"""Best-effort harness observations. Nothing here selects a launch model."""

import json
import os
import re
import stat
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

_MAX_DAY_ENTRIES = 4096
_MAX_HEADER = 512 * 1024
_MAX_TURN_BYTES = 16 * 1024 * 1024


def _model(value: object) -> str | None:
    # Only a short model identifier belongs in metadata or terminal output.
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/+@\[\]-]{0,159}", value):
        return value
    return None


def _rollout(home: str, thread: str) -> Path:
    # Codex names rollouts by thread creation (UUIDv7), even years later
    # on resume. The directory uses local time, which can differ from UTC.
    uid = UUID(thread)
    if uid.version != 7 or str(uid) != thread:
        raise ValueError("invalid thread id")
    created = datetime.fromtimestamp((uid.int >> 80) / 1000, timezone.utc)
    match = None
    for delta in (-1, 0, 1):
        day = created + timedelta(days=delta)
        directory = Path(home) / "sessions" / day.strftime("%Y/%m/%d")
        try:
            entries = os.scandir(directory)
        except FileNotFoundError:
            continue
        with entries:
            for i, entry in enumerate(entries):
                if i >= _MAX_DAY_ENTRIES:
                    raise ValueError("too many rollouts")
                if entry.name.startswith("rollout-") and entry.name.endswith(f"-{thread}.jsonl"):
                    if match is not None or not entry.is_file(follow_symlinks=False):
                        raise ValueError("ambiguous rollout")
                    match = Path(entry.path)
    if match is None:
        raise ValueError("missing rollout")
    return match


def codex_cursor(env: dict, cwd: str, session_id: str | None) -> dict | None:
    """Freeze the child's home and the previous EOF before a resume can append."""
    try:
        home = env.get("CODEX_HOME") or os.path.join(env.get("HOME") or Path.home(), ".codex")
        home = os.path.abspath(os.path.join(cwd, home))
        cursor = {"home": home, "start": time.time()}
        if session_id is not None:
            info = _rollout(home, session_id).lstat()
            if not stat.S_ISREG(info.st_mode) or not info.st_size:
                return None
            cursor.update(thread=session_id, device=info.st_dev, inode=info.st_ino, offset=info.st_size)
        return cursor
    except (OSError, TypeError, ValueError, AttributeError, OverflowError, RuntimeError):
        return None


def _events(stdout: str):
    for line in stdout.split("\n"):
        if line.strip():
            event = json.loads(line)
            if isinstance(event, dict):
                yield event


def _timestamp(stamp: str) -> float:
    parsed = datetime.fromisoformat(stamp)
    if parsed.tzinfo is None:
        raise ValueError("expected an absolute timestamp")
    return parsed.timestamp()


def _codex_model(cursor: dict, stdout: str, end: float) -> str | None:
    # exec --json currently has thread.started and turn.started, but no
    # turn id. Require the same number of new turns in the exact rollout.
    thread = None
    turns = []
    for event in _events(stdout):
        if event.get("type") == "thread.started":
            if thread is not None or not isinstance(event.get("thread_id"), str):
                return None
            thread = event["thread_id"]
        elif event.get("type") == "turn.started":
            if not thread:
                return None
            turns.append(event.get("turn_id"))
    if not turns or cursor.get("thread", thread) != thread:
        return None

    path = _rollout(cursor["home"], thread)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            return None
        header = json.loads(stream.readline(_MAX_HEADER))
        if header.get("type") != "session_meta" or header["payload"]["id"] != thread:
            return None
        if "thread" in cursor:
            if (info.st_dev, info.st_ino) != (cursor["device"], cursor["inode"]):
                return None
            stream.seek(cursor["offset"])
        size = info.st_size - stream.tell()
        if not 0 < size <= _MAX_TURN_BYTES:
            return None

        index = 0
        turn_id = model = None
        start = cursor["start"]
        while size:
            line = stream.readline(size)
            if not line.endswith(b"\n"):
                return None
            size -= len(line)
            event = json.loads(line)
            payload = event["payload"]
            kind = event["type"]
            if kind == "event_msg" and payload.get("type") == "task_started":
                stamp = _timestamp(event["timestamp"])
                if stamp > end:  # A later resume preceded delayed finalization.
                    break
                if stamp < start:
                    return None
                start = stamp
                turn_id = payload["turn_id"]
                if index >= len(turns) or not isinstance(turn_id, str) or not turn_id:
                    return None
                if turns[index] is not None and turns[index] != turn_id:
                    return None
                index += 1
                model = None
            elif kind == "turn_context":
                if not turn_id or payload["turn_id"] != turn_id or not start <= _timestamp(event["timestamp"]) <= end:
                    return None
                model = _model(payload.get("model"))
            elif kind == "session_meta":
                return None
        return model if index == len(turns) else None


def _single_model(usage: object) -> str | None:
    if isinstance(usage, dict) and len(usage) == 1:
        name, stats = next(iter(usage.items()))
        if isinstance(stats, dict):
            return _model(name)
    return None


def _claude_model(events) -> str | None:
    assistant = init = usage = None
    for event in events:
        if not isinstance(event, dict) or event.get("parent_tool_use_id") or event.get("isReplay"):
            continue
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            init = _model(event.get("model"))
            assistant = usage = None
        elif kind == "assistant":
            assistant = _model(event["message"].get("model"))
        elif kind == "result":
            usage = _single_model(event.get("modelUsage"))
    return assistant or usage or init


def observed_model(record: dict, stdout: str) -> str | None:
    """Read only provider fields, once at publication, independent of the verdict."""
    try:
        harness = record.get("harness") or "claude-code"
        if harness == "codex":
            cursor = record.get("_codex_cursor")
            cleanup = (record.get("owner_episode") or {}).get("cleanup") or {}
            exited = cleanup.get("child_exit_observed_at")
            end = _timestamp(exited) if exited else time.time()
            return _codex_model(cursor, stdout, end) if cursor else None
        if harness == "claude-code":
            if record.get("claude_protocol"):
                return _claude_model(_events(stdout))
            data = json.loads(stdout)
            return _claude_model(data if isinstance(data, list) else [data])
        if harness == "gemini":
            models = json.loads(stdout)["stats"]["models"]
            if any("roles" in stats for stats in models.values()):
                models = {k: v for k, v in models.items() if isinstance(v.get("roles", {}).get("main"), dict)}
            return _single_model(models)
        if harness == "antigravity":
            init = None
            for event in _events(stdout):
                if event.get("event") == "init":
                    if init is not None:
                        return None
                    init = event
                elif event.get("event") == "result":
                    if init is None or event["result"]["conversation_id"] != init["conversation_id"]:
                        return None
            if init:
                return _model(init["init"]["model"])
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        # Missing or malformed evidence must never change a spool's outcome.
        return None
    return None
