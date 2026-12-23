"""Recognize the shard kickoff in sessions created before Spindle recorded it.

The old spool's prompt is just the caller's task. Even a skeinless launch can
have a SKEIN-created shard. Look for the actual first user prompt, never a
mention in a later turn, tool output, or a different session in that worktree.
"""

import json
import os
import re
from pathlib import Path

_SHARD = "You are working in an isolated SHARD worktree.\n\n"
_HEADER = _SHARD + "Before starting work, orient yourself with SKEIN:\n1. Run: skein ignite --message "
_REBUILD = "Previous conversation transcript (sanitized: provider control notifications were removed):\n\n[user] "
_READ_LIMIT = 2 * 1024 * 1024


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list) and content and isinstance(content[0], dict):
        text = content[0].get("text")
        if isinstance(text, str):
            return text
    return ""


def _first_prompt(events, harness: str, session: str | None) -> str:
    for event in events:
        if not isinstance(event, dict):
            continue
        if harness == "codex":
            payload = event.get("payload")
            if not isinstance(payload, dict):
                continue
            if event.get("type") == "session_meta" and payload.get("id") != session:
                return ""
            # response_item also contains AGENTS.md and environment messages.
            if event.get("type") != "event_msg":
                continue
            if payload.get("thread_id", session) != session:
                return ""
            if payload.get("type") == "user_message":
                return _text(payload.get("message"))
            item = payload.get("item")
            if isinstance(item, dict) and item.get("type") == "UserMessage":
                return _text(item.get("content"))
        elif event.get("type") == "user":
            if harness == "gemini":
                return _text(event.get("content"))
            if session and event.get("sessionId", session) != session:
                return ""
            message = event.get("message")
            if isinstance(message, dict) and not event.get("isMeta"):
                return _text(message.get("content"))
    return ""


def _session_files(harness: str, session: str, env: dict):
    home = Path(env.get("HOME") or Path.home())
    if harness == "codex":
        root = Path(env.get("CODEX_HOME") or home / ".codex")
        yield from (root / "sessions").glob(f"*/*/*/rollout-*-{session}.jsonl")
    elif harness == "claude-code":
        root = Path(env.get("CLAUDE_CONFIG_DIR") or home / ".claude")
        yield from (root / "projects").glob(f"*/{session}.jsonl")
    elif harness == "gemini":
        yield from (home / ".gemini" / "tmp").glob(f"*/chats/session-*-{session[:8]}.json*")


def _opening_events(stream):
    """Read only through the first user turn, with a bound for broken logs."""
    remaining = _READ_LIMIT
    while line := stream.readline(remaining):
        remaining -= len(line)
        if line.strip():
            yield json.loads(line)


def _saved_prompt(harness: str, session: str | None, env: dict) -> str:
    if not isinstance(session, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", session):
        return ""
    for path in _session_files(harness, session, env):
        try:
            if not path.is_file() or path.suffix not in {".json", ".jsonl"}:
                continue
            with path.open("rb") as stream:
                if path.suffix == ".json":
                    data = json.loads(stream.read(_READ_LIMIT))
                    if isinstance(data, dict) and data.get("sessionId") == session:
                        return _first_prompt(data.get("messages", []), harness, session)
                    continue
                events = _opening_events(stream)
                if harness == "gemini":
                    # Gemini filenames only carry the first eight characters.
                    meta = next(events, None)
                    if not isinstance(meta, dict) or meta.get("sessionId") != session:
                        continue
                return _first_prompt(events, harness, session)
        except (OSError, ValueError, RecursionError, TypeError):
            continue
    return ""


def had_kickoff(spool: dict, env: dict | None = None, transcript: str | None = None) -> bool:
    """Prefer Claude's replayed initial prompt, including parks without a session ID."""
    harness = spool.get("harness", "claude-code")
    session = spool.get("session_id")
    shard_id = spool["shard"].get("shard_id") or spool.get("id")
    if not shard_id:
        return False
    prompt = ""
    # A respin transcript can start with just the coordinator's follow-up.
    # A retry, on the other hand, inherits tags (including "respin") but
    # records its own shard creation decision like any other first turn.
    continuation = "shard_created_by_spool" not in spool and str(spool.get("prompt", "")).startswith(
        f"Continue {session}: "
    )
    if transcript and harness == "claude-code" and not continuation:
        try:
            start = transcript[:_READ_LIMIT]
            events = (
                json.loads(start)
                if start.lstrip().startswith("[")
                else (json.loads(line) for line in start.splitlines() if line.strip())
            )
            prompt = _first_prompt(events, harness, session)
        except (ValueError, RecursionError):
            pass  # The provider may still have a usable history.
    if not prompt:
        try:
            prompt = _saved_prompt(harness, session, {**os.environ, **(env or {})})
        except (OSError, ValueError, TypeError):
            return False
    if harness == "claude-code":
        # A pre-upgrade rebuild opened a fresh session with the old
        # conversation. Only its first user turn can establish a kickoff.
        prompt = prompt.removeprefix(_REBUILD)
    if harness == "gemini" and prompt.startswith("System instructions: "):
        # Gemini prepends the system prompt to -p. Old respins didn't
        # persist that field, so use the start of the shard instructions.
        if "system_prompt" in spool:
            prompt = prompt.removeprefix(f"System instructions: {spool['system_prompt']}\n\n")
        else:
            _, marker, body = prompt.partition(_SHARD)
            prompt = marker + body
    return prompt.startswith(_HEADER) and f"\n2. Tender: skein shard tender {shard_id} --summary " in prompt[:1024]
