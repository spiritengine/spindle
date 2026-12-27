# Spindle

<!-- Uncomment once CI on master is green:
[![PyPI version](https://badge.fury.io/py/spindle-mcp.svg)](https://pypi.org/project/spindle-mcp/)
[![CI](https://github.com/spiritengine/spindle/actions/workflows/ci.yml/badge.svg)](https://github.com/spiritengine/spindle/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
-->

MCP server for multi-harness AI agent delegation. Hand a task to an agent (Claude Code, Codex, Gemini, Kimi) and get its result back: MCP `spin` waits for the agent by default, and `wait=False` launches it in the background so you can fan out several and collect them with `spin_wait`. Optional git worktree isolation keeps parallel work from colliding.

## Features

- **Blocking by default** - `spin` returns the agent's result; pass `wait=False` for an ID and `spin_wait` for fan-out
- **Gather or yield** - `spin_wait` returns a whole batch at once, or one spool at a time as each finishes
- **Permission profiles** - Control what tools child agents can use (readonly, careful, full)
- **Shard isolation** - Run agents in their own git worktrees to prevent conflicts (bwrap-contained on Linux)
- **Model selection** - Route tasks to different models per-agent
- **Session continuity** - Resume conversations while the upstream provider session remains available; saved transcripts remain available for manual reconstruction when it does not
- **Rich querying** - Search, filter, peek at running output, export results
- **`spindle doctor`** - One command to check the install: versions, paths, spool store, detected harnesses, and an optional live read-only smoke

## Requirements

- Linux. macOS is supported but not tested extensively; reports and
  contributions are welcome. Windows is not supported; use WSL2, which works
  like native Linux.
- Python 3.11+. On Linux, use a build whose `os` module has `pidfd_open`
  (`python3 -c 'import os; print(hasattr(os, "pidfd_open"))'`); Spindle uses it
  to confirm that a crashed spool process is gone. Without it, spools that
  finish normally still settle, but a spool whose owner and watchdog both
  crash, or whose launch dies before its owner starts, can never be settled,
  not even with `spindle repair`. Some older standalone builds lack it,
  including the uv-managed 3.11.11, 3.12.8 and 3.13.1 builds from late 2024;
  current uv-managed builds have it.
- At least one harness CLI, installed and already authenticated. Spindle shells
  out to the CLI you already use and inherits its login — it never asks for an
  API key of its own:
  - [Claude CLI](https://docs.anthropic.com/en/docs/claude-code) (`claude`) — the default harness
  - [Codex CLI](https://developers.openai.com/codex/cli/) (`codex`)
  - [Gemini CLI](https://github.com/google-gemini/gemini-cli) (`gemini`)
  - [Kimi Code CLI 2.x](https://moonshotai.github.io/kimi-code/) (`~/.kimi-code/bin/kimi` or `kimi` on PATH)
  - [Google Antigravity CLI](https://antigravity.google/docs/cli/reference/) (`agy` on PATH, personal Google sign-in)
- Git (for shard/worktree functionality)
- `bwrap` (bubblewrap), on Linux, for filesystem-contained shards and every
  non-`full` Kimi launch. Antigravity requires it for readonly, research and all
  shard launches, along with `xdg-dbus-proxy`, `gdbus`, and `libseccomp.so.2`
  for its private credential runtime. Bubblewrap does not exist on macOS: shards there are
  plain git worktrees with no filesystem containment, and `spindle doctor` says
  so. On macOS, treat `shard` / `careful+shard` as conflict isolation, not a
  sandbox.

## Install

```bash
uv tool install spindle-mcp
```

`pip install spindle-mcp` also works, in a virtualenv on Python 3.11+.

> **macOS:** use `uv`. macOS ships Python 3.9 and no `pip` on `PATH`, so the
> `pip` line above fails before it starts, and `python3 -m pip install
> spindle-mcp` reports `No matching distribution found`, which looks like the
> package does not exist when it means the interpreter is too old.
> `uv tool install` fetches a suitable Python itself. `brew install python@3.12`
> and a venv works too.

Check what the install can actually see and do:

```bash
spindle doctor
```

Doctor reports this CLI's version and path, whether the service on the port is
this same install, whether the spool store is writable, and which harness CLIs
it found. Add `--smoke` to have it spawn one real read-only headless agent per
harness and verify the answer comes back:

```bash
spindle doctor --smoke
```

Add to Claude Code's MCP config (`~/.claude.json`):

```json
{
  "mcpServers": {
    "spindle": {
      "command": "spindle",
      "args": ["serve"]
    }
  }
}
```

The `serve` argument is required. Bare `spindle` is a subcommand dispatcher with
no default: it prints its usage message to stdout, the same pipe the MCP client
reads, and exits 0, so a config without `args` fails as an unexplained
`CONNECTION_CLOSED` with nothing logged anywhere.

Or let the CLI write it for you:

```bash
claude mcp add spindle --scope user -- spindle serve
claude mcp list   # spindle: ... - Connected
```

That runs spindle over stdio, which needs no background service. Run a service
only if you want the HTTP transport or a shared long-lived instance — see
[Background service](#background-service).

## Command line

The core spawn-and-collect loop and the addressable capture reader are
available as subcommands, so you can drive spindle from a shell or a script
without an MCP client. (Search, grep, stats, export, and the shard commands are
MCP-only for now.) Commands print JSON by default; `--human` prints text where
the command supports it.

```bash
# Spawn an agent (returns a spool id immediately)
spindle spin "Summarize this module" --harness codex --permission readonly -d /path/to/project

# Any built-in harness or lodged profile name works
spindle spin "Quick pass" --harness claude-code --model haiku
spindle spin "Alt endpoint" --harness my-profile

# Collect
spindle unspool <spool_id>
spindle spools --human
spindle peek <spool_id> -n 100
spindle wait <id1>,<id2> --mode yield
spindle drop <spool_id>

# Browse the saved capture, then retrieve an address or normalized collection
spindle reap <spool_id>
spindle reap <spool_id>/final
spindle reap <spool_id>/messages/-10:

# Settle custody only when doctor reports an abandoned owner episode
spindle repair <spool_id> --attest-dead

# This install
spindle --version
spindle doctor [--smoke] [--json] [--port N]
spindle status [--port N]
```

`spindle spin` takes the same harness names as the `spin` tool: the five
built-ins plus any lodged profile. An unknown name is an error, not a silent
fallback to Claude Code.

## Usage

### Basic: Launch and receive the result

MCP `spin` and `respin` block by default and return an object with `spool_id`,
`status`, and `result`. The CLI and synchronous Python launch helpers still return
an ID immediately. The examples below show MCP tool arguments and result values.
`working_dir` is required for every harness: the server's cwd is not your project.

```python
completion = spin("Research the Python GIL", working_dir="/project")
# {"spool_id": "abc123", "status": "complete", "result": "..."}
spool_id = completion["spool_id"]
result = completion["result"]
```

Pass `wait=False` when you need an immediate ID, including every launch in a
parallel batch. A detached launch does not notify you; call `spin_wait` to receive
completion. `spool_retry` remains detached too.

```python
spool_id = spin("Research the Python GIL", working_dir="/project", wait=False)
spin_wait(spool_id)
```

Blocking success and terminal failure return one JSON object in text content and
in MCP `structuredContent`. Failures carry `status="error"`, `"timeout"`, or
`"abandoned"` and a rendered failure message in `result`. Successful long results
use `unspool`'s head/tail budget and full/page/export retrieval breadcrumbs.
Pre-launch failures retain their existing error string and
`structuredContent={"result": "Error: ..."}`. Detached success retains bare ID text
and `structuredContent={"result": "abc123"}`.

`timeout` is the agent's kill deadline. Optional `wait_timeout` only bounds the
subscription: expiry returns the ID, current status, `wait_timed_out=true`, and
instructions to call `spin_wait` again. If the spool has finished when the
deadline is checked, its terminal result is returned instead. Omitting
`wait_timeout` or setting it to `0` means no deadline. Client deadlines can also
end a wait.

To find a spool while its blocking call is pending, supply a unique tag, then
look in `spools()`, which includes tags, working directories, harnesses, prompts,
and session IDs. Tags are not aliases or enforced unique names. Progress is
shown in the client UI; it is not a model-visible handle. Cancelling a wait never
cancels its spool. A reload or connection loss can end pending waits without
returning a result; recover the ID with `spools()`, then `unspool(id)` or
`spin_wait(id)` after reconnecting.

### Permission profiles

Control what tools the spawned agent can use:

```
# Read-only / manual: the one tight, no-exec tier (allowlist-enforced)
spin("Analyze the codebase", permission="readonly", working_dir="/project")   # "manual" is an alias

# Careful (default): classifier-vetted auto — CC vets each tool call server-side
spin("Fix this bug", permission="careful", working_dir="/project")

# Full access: for initial setup, dependency installs, environment provisioning
spin("Set up a new Python project with dependencies", permission="full", working_dir="/project")

# Shard: Full access + auto-isolated worktree (common for risky work)
spin("Refactor the auth system", permission="shard", working_dir="/project")

# Careful + shard: classifier-vetted, isolated worktree (bwrap-contained on Linux)
spin("Update configs", permission="careful+shard", working_dir="/project")

# Research: web/file research routed to a SKEIN site, a single file, or a directory
spin("Research deepseek vs kimi", permission="research", research_target="site:spindle-development", working_dir="/project")
```

Profiles (claude-code harness):
- `readonly` (alias `manual`): Read, Grep, Glob, safe bash (ls, cat, git status/log/diff). The only tier still governed by an allowlist — no python, no find, no write. This is the tight, inspectable, manual option.
- `careful` (default): now an alias of `auto`. No allowlist; runs under `--permission-mode auto`, where Claude Code vets each tool call server-side on intent. Use it for most code work including reviews/fells. (It used to be a Bash allowlist that gated capability on command *phrasing*, not security — `auto` removes that gate.)
- `full`: No restrictions
- `shard`: Full access + auto-creates isolated worktree (bypass inside the shard; bwrap-contained on Linux only)
- `careful+shard`: `auto` semantics + auto-creates isolated worktree (bypass inside the shard; bwrap-contained on Linux only)
- `research`: Read, Grep, Glob, WebFetch, WebSearch, curl, jq, safe bash; no python/find; requires `research_target` (Write/Edit added when target is `file:` or `dir:`)
- `research+shard`: research tools + auto-creates isolated worktree

Web-egress work (WebFetch, WebSearch, curl) belongs in `research` — the other code tiers intentionally have no web access so they're safe for code review and code-modifying work.

You can also pass explicit `allowed_tools` to override the profile.

Codex harness: each profile maps to a codex `--sandbox` tier (`readonly` → `read-only`,
`careful` → `workspace-write`, `full` → `danger-full-access`), and the research profiles to
a codex permissions profile that reads everything, writes only the research target's
directory and has the network on (the full table is in
[docs/CODEX_SETUP.md](docs/CODEX_SETUP.md#sandbox-policies)). Every tier except
`danger-full-access` also pins `approval_policy=never`, so an approval setting in
`~/.codex/config.toml` cannot re-run a command the sandbox denied outside it; a command
matching a saved codex `allow` rule is the exception
([Saved allow rules](docs/CODEX_SETUP.md#saved-allow-rules)). A shard spool runs codex's
sandbox inside Spindle's bwrap wrapper and is refused if that sandbox cannot start there. A
`readonly` codex spool has no network, so it cannot run `skein`. A `careful` codex spool
cannot commit (codex keeps `.git` read-only); use `careful+shard`. Network access inside
`workspace-write` follows codex's own `[sandbox_workspace_write] network_access` setting.

### Isolated workspaces with shards

Run agents in isolated git worktrees to prevent conflicts:

```
# Agent works in its own worktree
spool_id = spin("Refactor auth module", shard=True, wait=False, working_dir="/project")

# Check shard status
shard_status(spool_id)

# Wait for the agent, then merge the reviewed changes
spin_wait(spool_id)
shard_merge(spool_id)

# Or discard if not needed
shard_abandon(spool_id)
```

Shards create a git worktree + branch. If SKEIN is available, uses `skein shard spawn` for richer tracking. Falls back to plain git worktree otherwise.

### Wait for completion

`spool_ids` is one comma-separated string, not a list. Use gather when work can
wait for the whole batch. Use yield only when you will act on each completion;
it returns one JSON object, and the next call must use that object's `remaining`
IDs.

```
import json

# Spawn multiple agents
id1 = spin("Find all TODO comments", wait=False, working_dir="/project")
id2 = spin("List unused imports", wait=False, working_dir="/project")
id3 = spin("Check for type errors", wait=False, working_dir="/project")

# Gather: block until all complete, get all results
results = spin_wait(f"{id1},{id2},{id3}", mode="gather")

# Yield: return one completion, then wait only on the returned remaining IDs
completion = json.loads(spin_wait(f"{id1},{id2},{id3}", mode="yield"))
completion = json.loads(spin_wait(",".join(completion["remaining"]), mode="yield"))

# With timeout
results = spin_wait(f"{id1},{id2}", mode="gather", timeout=300)
```

Claude Code may move a long MCP call to the background and promise a later task
notification. Headless sessions wait in-band, so use `wait=False` for fan-out.
A background notification promise means the existing `spin` or `spin_wait` is
still running and is now the subscription for those IDs. Do not start another wait over any of
the same IDs: each extra call creates another subscription and later re-delivers
the same results. Continue unrelated work. If none remains, ending the turn
without another tool call is correct; the task notification will wake the
session when the wait returns.

MCP `spin_wait` responses use the same default 50,000-character result budget as
`unspool`. Yield truncates an oversized result with retrieval instructions;
gather also limits the aggregate response and replaces bodies that do not fit
with explicit `unspool("spool-id")` breadcrumbs. Full results remain in
`~/.spindle/spools`. The `spindle wait` CLI retains complete output for script
compatibility.

### Time-based waiting

Simple timed waiting with `spin_sleep`:

```
spin_sleep("90m")       # Sleep for 90 minutes
spin_sleep("2h")        # Sleep for 2 hours
spin_sleep("30s")       # Sleep for 30 seconds
spin_sleep("06:00")     # Wait until 6 AM
```

Or use `spin_wait` with the `time` parameter:

```
spin_wait(time="90m")
spin_wait(time="06:00")  # Handles next-day wraparound
```

Useful for periodic check-in loops (e.g., QM/dancing partner patterns).

### Model selection and timeouts

```
# Route quick tasks to haiku (fast, cheap)
spin("Summarize this file", model="haiku", working_dir="/project")

# Complex work to opus
spin("Design the new architecture", model="opus", working_dir="/project")

# Frontier reasoning: "fable" is the CLI's rolling alias (provider-dependent)
spin("Untangle the scheduler race", model="fable", working_dir="/project")

# Pin a generation instead of riding the rolling alias
spin("Implement the new architecture", model="opus-5.5", working_dir="/project")   # claude-opus-5-5
spin("Reproduce last month's review", model="fable-5", working_dir="/project")      # legacy claude-fable-5

# Auto-kill if it takes too long
spin("Should be quick", timeout=60, working_dir="/project")
```

### Continue a session

```
# Continue using the completed spool's ID (a raw session ID also works)
completion = respin(spool_id, "Follow up question")
new_id = completion["spool_id"]
```

Claude Code, Codex and Gemini shard sessions that received SKEIN ignition
instructions keep the same agent name across respins, even after retirement.
Spindle adds a reminder to the harness input and leaves the stored prompt
unchanged. For older shard spools without a recorded kickoff decision, it uses
a conditional reminder when the project has SKEIN and the spool is not marked
`skeinless`. A Claude session rebuilt from
its transcript gets the conditional reminder too. That decision is carried into
later respins. The reminder comes first, so a slash command sent as a respin to
such a session is read as text. `spool_retry` starts
a new session and applies the usual first-spin instructions.

If Claude reports that the provider session is unavailable or expired, the respin terminates with that provider error. Antigravity respin is intentionally rejected because its contained history is disposable; start a fresh `spin()` or `spool_retry()` with the original task context.
The saved transcript remains available for manual reconstruction in a new conversation.

### Cancel running work

```
spin_drop(spool_id)
```

### List spools

```
spools()                       # live spools, including older ones with preserved shards or outstanding duties
spools(include_archived=True)  # also spools archived after a week untouched
```

`spindle spools`, MCP `spools()` and `spool_info(id)` show `observed_model`,
the model the harness reported for that execution. Spindle saves it when
the spool finishes. JSON shows `null` while it runs, for older records and
when the evidence is missing or ambiguous. `spindle spools --human` shows
`unknown` in those cases.

The optional `model` in the full record still describes launch selection.
For example, a Codex spin pinned to `gpt-6.2-astra` can have a respin that
reports `gpt-6.3-astra`. Each has its own observation. Codex resume still
uses the CLI's current settings. See [what each harness reports](docs/MULTI_HARNESS_GUIDE.md#observed-models).

### Large results

Most results are small and return whole. Very long results (over ~50K chars)
are truncated by `unspool()` to their head and tail, with a breadcrumb showing
how to retrieve the rest. The full text always stays in the spool; truncation
only shapes the default read.

```
# Default read - budgeted (head + tail if the result is huge)
unspool(spool_id)

# Get the entire result, no truncation
unspool(spool_id, full=True)

# Page through a slice
unspool(spool_id, offset=12000, limit=20000)

# Write the full result to a file (agent-driven, not automatic)
spool_export(spool_id, format="md", output_path="/tmp/result.md")
```

Tune the thresholds with `SPINDLE_UNSPOOL_MAX_CHARS` (default 50000),
`SPINDLE_UNSPOOL_HEAD_CHARS` (12000), and `SPINDLE_UNSPOOL_TAIL_CHARS` (12000).

### Addressable capture reading

`spool_reap` and `spindle reap` read the saved spool record and stdout/transcript
capture without requesting provider history. Lookups by spool ID and session
views include archived runs. If reap times out waiting for an archive move,
it reports `archive_busy` so the read can be retried. The reader creates no persistent
index and does not launch, resume, or finalize work. Starting the CLI retains
its existing store cleanup and recovery behavior; the MCP reader itself does
not request maintenance.

CLI and MCP return text by default. A bare spool ID shows each captured Prompt
and model Message as a short line, with consecutive tool requests/results grouped
into copyable ranges. Excerpts are at most 160 characters. Saved final output
and raw records have separate addresses. Use collection paths directly without
browsing first:

```bash
spindle reap abc
spindle reap abc/messages/-10:
spindle reap abc/prompts
spindle reap abc/tool-results/Bash/-10:
spindle reap abc/tool-calls/Bash/-10:
spindle reap abc/events/5 def/events/-1 ghi/events/5:40
spindle reap abc/events/-10:
spindle reap abc/events/:10
spindle reap abc/events/::2
spindle reap abc/events/::-1
spindle reap abc/events/40:90 --filter message
spindle reap abc/messages/-10: --outline
spindle reap abc events/5
spindle reap abc/final
spindle reap abc/raw/-1 --json
```

Selectors use **literal Python list indexing and slicing**: zero-based indices,
negative indices from the end, exclusive stop, omitted bounds, and positive or
negative steps. Reverse slices return entries in reverse order. Out-of-range
indices are errors; slices clamp, and empty slices return an ordinary empty
selection. Step zero is an error. There are no one-based or inclusive hyphen
ranges, and no `--last` flag.

Collections:

- `ID/events` is the ordered normalized chronology, including the saved source
  prompt and captured prompts, model messages, tool requests and results. It
  excludes separately saved final output, so duplicate finals do not change its
  length. These indexes are not raw capture record numbers.
- `ID/messages` contains model-authored messages only.
- `ID/prompts` contains the saved source prompt and captured user-role prompts,
  including injected/delivered prompts. It neither infers human authorship nor
  removes repeated text. Provider replay/synthetic flags remain in JSON details.
- `ID/tool-calls` and `ID/tool-results` contain requests and results. Add an exact
  tool name before the optional index/slice, such as `ID/tool-results/Bash/-10:`.
  For a name that looks like an index or slice, include the selector explicitly:
  `ID/tool-results/0/:` means all results from the tool named `0`.
  Named results resolve through their linked originating request. Unlinked
  results remain in the unqualified collection, with no invented association.
- `ID/final` reads the separately saved result, which need not be the last message.
- `ID/raw` contains raw captured records and accepts indexes and slices.

Indexing/slicing happens after choosing the collection and optional tool name.
Additional `--filter` flags narrow the sliced selection; they never add entries.
For example `abc/events/40:90 --filter message` keeps model messages among
chronological entries 40 through 89. Filters are `prompt`, `message`,
`tool-calls`, and `tool-results`; `user`/`agent` remain aliases and the legacy
`messages` filter means both roles. Repeated filters are unioned. The legacy
`--tool` flag implies/requires `tool-calls` and narrows that filter only.

Multiple selectors may span unrelated spools. Results preserve selector order
and Python order within each selector, deduplicating the first occurrence of
an entry. Normalized hits carry canonical `ID/events/N` addresses regardless of
which collection found them. A bare spool ID followed by relative paths remains
convenient; use fully qualified selectors when spanning spools. A literal leaf
selection returns its content directly. Collections and batches label kind and
address, even when only one entry matches.

`--outline` / `outline=True` shows previews of a selection. Every message keeps
its own line. Tool groups retrieve exactly their shown members; sparse and
reverse selections remain separate rows where grouping would widen or reorder
them. Groups longer than 200 entries split into separately retrievable ranges.
The reader never silently drops items to make an outline fit: follow the printed
continuation when a page reaches the character budget. Cross-spool outlines
keep addresses fully qualified. Session browse (`--session`) lists up to eight
saved spools per page, ordered by creation time, with statuses and message
excerpts. It explicitly covers saved captures sharing `session_id` only.

The MCP tool uses the same syntax through its existing fields:

```python
spool_reap("abc")
spool_reap("abc/messages/-10:")
spool_reap("abc/prompts")
spool_reap("abc/tool-results/Bash/-10:")
spool_reap("abc/events/5", addresses="def/events/-1,ghi/events/5:40")
spool_reap("abc", addresses="events/40:90", filters="message", outline=True)
spool_reap("abc/events/::-1", format="json")
spool_reap("abc/final", offset=20000, limit=20000)
spool_reap("abc/final", full=True)
spool_reap("abc", session=True, after="run:previous-spool")
```

CLI `--json` and MCP `format="json"` return detailed `spindle.reap/v1` objects.
A bare JSON request retains the legacy collection-tree outline unless explicit
`outline=True` is supplied. Existing explicit `run:ID/events/N` paths still
mean raw capture records, and `run:ID/events/N/parts/P` means normalized source
positions. `run:ID/messages` retains both roles. Legacy inclusive
`run:ID/... .. run:ID/...` ranges (without spaces) remain accepted. Relative
`events/N/parts/P` and `prompt` remain legacy aliases; relative `events/N` now
means the normalized chronology. Detailed JSON retains `source_address` and,
for logical paths, `details.legacy_address`. New indexes describe the observed
capture and may change if an unfinished capture is rewritten or reinterpreted;
they are not a persistent index or a promise of provider-history stability.
JSON selections using exclusively legacy addresses retain their original
capture-order unions and continuation shape; logical selectors use Python and
request order as described above.

Unknown harnesses retain raw/final access with explicit support notices.
Growing captures are read to one observed byte boundary. Incomplete trailing
material, malformed records, warnings, and truncation remain visible, including
for empty selections. Text uses Prompt/Message labels, escapes terminal controls
(except newline/tab) and lone surrogates, and preserves ordinary Unicode. JSON
retains captured values losslessly. Notices begin with `Spindle:`. The CLI exit
code follows the reader's structured success fact.

Ordinary pages obey `SPINDLE_UNSPOOL_MAX_CHARS` (50,000 rendered characters by
default), measured on the chosen text or JSON output. Content defaults to at
most 20,000 characters per entry and 200 entries per page. `offset` and `limit`
apply to each selected entry; the total response budget may further shorten a
large entry. Follow **more content** for the next character chunk of that exact
entry, and **more entries** for subsequent entries. These are separate cursors;
follow both if both appear. Entry continuations repeat the original selector,
slice, filters and controls with `after` set to the last returned canonical
address, preserving reverse order. Session continuations use a `run:ID` cursor.

`full=True` / `--full` bypasses content character budgets but retains the
200-entry limit. It cannot combine with `offset` or `limit`; outlines reject
all three controls. If even navigation cannot fit, the reader returns an
explicit error rather than a continuation that cannot advance.

### Search and filter

```
# Search prompts and results
spool_search("authentication")

# Filter by status and time
spool_results(status="error", since="1h")

# Regex search across all spool results
spool_grep("error|failed|exception")

# Dig into one huge result - matching lines with context, no full pull
spool_grep("error|failed", spool_id="abc123", context=3)

# Get statistics
spool_stats()

# Export to file
spool_export("all", format="md")
```

## Multi-Harness Support

Spindle supports multiple AI agent harnesses, allowing you to choose the best tool for each task.

### Available Harnesses

**Claude Code** (default) - Anthropic's Claude models via `claude` CLI
- Superior code understanding and reasoning
- Best for complex refactoring, architecture decisions
- Use `harness="claude-code"` or omit harness parameter

**Codex CLI** - OpenAI models via `codex` CLI
- Good for quick edits, simple tasks, prototyping
- Requires ChatGPT Plus/Pro/Enterprise
- The default, `sol` and `codex` select `gpt-6.2-sol`. The rolling `astra` alias now selects `gpt-6.3-astra`. On a fresh spin, pin that release with `6.3` or `6.3-astra`, or the previous one with `6.2` or `6.2-astra`.
- Other choices include `terra` (`gpt-6.1-terra`, Codex >=0.159.0), `luna` (`gpt-6-luna`), `reserve` (`gpt-reserve`), or a full model name.
- Use `harness="codex"`

**Gemini CLI** - Google's Gemini models via `gemini` CLI
- Full agent with tool use, file access, multi-step reasoning
- Generous free tier (1000 req/day with Google account)
- `pro` selects 3.1 Pro Preview (default), `flash` and `video` select 3.8 Flash, and `flash-lite` selects 3.5 Flash-Lite.
- `helium` requests `gemini-helium`. Use `4-helium` for the separately listed `gemini-4-helium`. Gemini also accepts `carbon`, `neon`, `hydrogen`, their `4-` forms and full model names. Google redirects `argon` and `4-argon` to Carbon at Carbon rates for existing projects only.
- Native video: put `@clip.mp4` in the prompt and set `working_dir` to its directory. Verified with Gemini CLI 0.39.1; local files are limited to 20 MiB. See [video setup and limits](docs/GEMINI_VIDEO.md).
- Use `harness="gemini"`

**Kimi Code CLI 2.x** — Kimi Pro subscription via `managed:kimi-code`
- The default, `latest`, `thinking`, `k3.1`, and `k3.1-pro` select `kimi-code/k3.1-pro` (K3.1 Pro). `code` selects K2.8 Preview because the subscription lacks standard K2.7 Code.
- `highspeed` and `k3.1-pro-highspeed` select K3.1 Pro Highspeed. `k2.7-code-highspeed` uses an unversioned provider ID. `k3` and `k3-256k` are retiring. Spindle keeps both pins pending confirmation of the cutoff. `k2.6`, `k2.7` and `k2.7-code` fail explicitly.
- Uses `kimi -p ... --output-format stream-json`. The stored result contains the answer only; failures are errors. `respin` continues the session ID returned by Kimi. Legacy 1.x sessions require a fresh spin.
- Prompt mode automatically permits shell commands and file operations, subject to configured deny rules. **This is a shell-capable agent**, including when called by Mill. `system_prompt` is prepended as user instructions, not installed as a privileged system message.
- Default, `careful`, `readonly`, and `manual` allow writes to the working directory and six Kimi data paths: `sessions/`, `locks/`, `credentials/`, `oauth/`, `logs/`, and `session_index.jsonl`. Kimi's installed binary and user-level config, hooks, plugins, and MCP declarations stay read-only. The workspace catalog and disposable cache use private storage.
- `research` adds a file or directory output target. `shard`, `careful+shard`, and `full` with shard intent substitute the shard worktree and leave external Git metadata read-only. `research+shard` adds its file or directory target to that boundary. Contained launches use private `/tmp`, `/run`, PID, IPC, and UTS namespaces with a shared network. `full` without a shard runs outside bwrap.
- State defaults to `~/.kimi-code`; override with `KIMI_CODE_HOME` (absolute with shards). `working_dir` is required and becomes process cwd. Bubblewrap is required for contained launches.
- Use `harness="kimi"`. See [migration and live evidence](docs/KIMI_CODE_2.md) for aliases, permissions, and verification.

**Google Antigravity CLI** uses the official `agy` with personal Google sign-in.

- Use `harness="antigravity"` or `spindle spin --harness antigravity`.
  The default model is `gemini-4-hydrogen-low` and `helium` selects
  `gemini-helium-low`. Full catalog slugs such as
  `gemini-4-neon-high` keep their effort suffix.
- Spindle starts the embedded CLI with AI credit overages disabled. Each spool
  records agy's conversation ID and any reported usage. Use a fresh spin or
  `spool_retry` for another run.
- `careful` uses Google's auto review. `readonly`, `research` and shards
  require the Spindle filesystem boundary and a filtered connection to the
  signed-in account's login keyring. See [Antigravity permissions and runtime](docs/MULTI_HARNESS_GUIDE.md#antigravity-permissions-and-runtime).

The December 18, 2026 audit found no change to Claude's rolling aliases.
The CLI resolves `sonnet` (default), `opus` and `haiku` to 5.5 and `fable` to 5.2
on direct Anthropic. Other providers and overrides can differ. Codex dropped
the `5` and `5-mini` shortcuts after API shutdown. Full IDs still pass through.
Gemini keeps its default pending a successful Helium CLI test.
See the [model refresh evidence and decisions](docs/MODEL_REFRESH_2026_12_18.md)
and [Codex account/version notes](docs/CODEX_SETUP.md#model-selection).

### Basic Usage

```python
# Claude Code (default) - best for complex work
spool_id = spin("Refactor the auth module to use dependency injection", wait=False, working_dir="/project")

# Codex CLI - fast for simple tasks
spool_id = spin(
    prompt="Add error handling to this function", harness="codex", working_dir="/path/to/project", wait=False
)

# Gemini CLI - fast with free tier
spool_id = spin(prompt="Summarize this codebase", harness="gemini", working_dir="/path/to/project", wait=False)

# Kimi CLI - fast reasoning with thinking mode
spool_id = spin(prompt="Analyze this bug", harness="kimi", working_dir="/path/to/project", wait=False)

# All harnesses use the same API
spin_wait(spool_id)
result = unspool(spool_id)  # Auto-detects harness
```

### Choosing a Harness

**Use Claude Code when:**
- Task requires deep reasoning or architecture decisions
- Working on complex refactoring across multiple files
- Need thorough code review or analysis

**Use Codex when:**
- Need quick edits or simple implementations
- Prototyping or exploring ideas rapidly

**Use Gemini when:**
- Want fast results without API key management (Google account login)
- Running many parallel tasks on a budget (free tier)
- Need a quick general-purpose agent

**Use Kimi when:**
- Need thinking mode for complex reasoning at speed

### Requirements

**Claude Code:**
- [Claude CLI](https://docs.anthropic.com/en/docs/claude-code) installed and authenticated

**Codex CLI:**
- [Codex CLI](https://developers.openai.com/codex/cli/) installed (`npm i -g @openai/codex`)
- ChatGPT Plus/Pro/Enterprise subscription

**Gemini CLI:**
- [Gemini CLI](https://github.com/google-gemini/gemini-cli) installed (`npm i -g @google/gemini-cli`)
- Google account login (`gemini` → "Login with Google") or `GEMINI_API_KEY` env var

**Kimi CLI:**
- [Kimi Code CLI 2.x](https://moonshotai.github.io/kimi-code/) installed
- Auth via `~/.kimi-code/bin/kimi login`; subscription models in `~/.kimi-code/config.toml`
- Bubblewrap (`bwrap`) installed for normal use; only `permission="full"` opts
  out of Spindle's external filesystem containment

See [docs/MULTI_HARNESS_GUIDE.md](docs/MULTI_HARNESS_GUIDE.md) and [docs/CODEX_SETUP.md](docs/CODEX_SETUP.md) for detailed documentation.

## Profiles

A **profile** is a named, lodged configuration: a base harness plus a set of
overrides (model, alt-endpoint env, extra CLI flags). The motivating use is
running any Anthropic-compatible model through the existing Claude Code harness
by injecting `ANTHROPIC_BASE_URL` / `ANTHROPIC_API_KEY` / `CLAUDE_CONFIG_DIR`
into the spawned child — spindle's output parsing, `unspool`, and `respin` all
work unchanged because the child is still plain Claude Code.

A profile is a **folder** (the folder name is the profile name) containing a
single `profile.json`. Profiles are discovered from two locations, later
overriding earlier:

1. **Canonical:** `~/.spindle/profiles/<name>/profile.json` — where real,
   private profiles live, outside any repo.
2. **Dev convenience:** `./profiles/<name>/profile.json` relative to the current
   working directory (gitignored).

Use a profile by passing its name as `harness`:

```python
# Define ~/.spindle/profiles/my-endpoint/profile.json, then:
completion = spin("Summarize this module", harness="my-endpoint", working_dir="/proj")
completion = spin("Quick pass", harness="my-endpoint", model="fast", working_dir="/project")  # profile model_aliases
result = completion["result"]
```

Built-in harness names (`claude-code`, `codex`, `gemini`, `kimi`, `antigravity`) always win
over a same-named profile. `spin_harnesses()` lists lodged profiles alongside
the built-ins.

### profile.json fields

All fields are optional except that the file must parse as a JSON object:

- `description` — one-liner shown in `spin_harnesses()`
- `harness` — base harness (default `"claude-code"`; only `"claude-code"` is
  supported as a base in v1)
- `model` — default model (a caller-passed `model` still wins)
- `model_aliases` — profile-scoped alias map applied to the caller's `model`
- `base_url` — sets `ANTHROPIC_BASE_URL`
- `api_key` — sets `ANTHROPIC_API_KEY`
- `config_dir` — sets `CLAUDE_CONFIG_DIR` (defaults to an isolated per-profile
  dir when `base_url` is set, so the child doesn't load your real `~/.claude`)
- `env` — arbitrary extra child env vars
- `extra_args` — flags appended verbatim to the `claude` CLI

### Secret resolution

`base_url`, `api_key`, `config_dir`, each `env` value, and each `extra_args`
element are resolved fresh at spawn time (so rotated secrets take effect on
respin):

1. Spindle reads the optional `$SPINDLE_HOME/env` (default `~/.spindle/env`)
   using the format below. File values override variables inherited by the
   Spindle process, matching the historical systemd service. An explicit
   per-spin `env` assignment overrides
   the same final child variable after profile resolution; it is persisted in
   the spool record, so it is not a `${VAR}` template source for profile secrets.
2. `${ENV_VAR}` is expanded from that combined environment. If a referenced
   variable is unset, launch fails before a spool is created and names the
   profile, variable, and env-file path.
3. A value containing `op://` is resolved via `strongbox inject` (if `strongbox`
   is on PATH) or `op inject` (if `op` is on PATH); if neither exists it's left
   literal. This keeps 1Password/strongbox an optional convenience — the
   `${ENV}` path needs no external tool.

The env file supplies in-memory child environments, including Gemini's
`GEMINI_API_KEY`, and is read again on respin. Antigravity filters the child
environment to preserve personal Google sign-in. The file's values stay out of
spool records and Spindle output.

The env file accepts UTF-8 `NAME=value` assignments, one per line (LF or CRLF).
Blank lines and whole-line comments starting with `#` or `;` are ignored.
Names use ASCII letters, digits, and underscores, with no leading digit.
Spaces, tabs, and carriage returns around names and values are trimmed unless
quoted or escaped. Unquoted values keep interior quotes and spaces literally,
and a backslash escapes the next character. A value starting with a quote
must be enclosed in a single matching pair. Single quotes preserve backslashes
literally. Double quotes unescape only backslash, double quote, dollar sign,
and backtick. Values are never expanded or executed. The last valid assignment
for a name wins. Spindle skips multiline quotes, backslash continuations,
adjacent quoted pieces, and invalid lines, including invalid UTF-8, NUL, and
byte order marks. Warnings identify the file and line number once per file
version.

See [examples/profiles/anthropic-compatible/](examples/profiles/anthropic-compatible/)
for a worked example and the full schema reference.

## API

### Unified API (works with all harnesses)

| Tool | Purpose |
|------|---------|
| `spin(prompt, permission?, research_target?, shard?, system_prompt?, working_dir, allowed_tools?, tags?, model?, timeout?, skeinless?, harness?, env?, base_branch?, wait?, wait_timeout?)` | Spawn agent and return {spool_id, status, result}; wait=False returns ID immediately |
| `unspool(spool_id, full?, offset?, limit?)` | Read a spool's saved result (auto-detects harness, non-blocking; truncates huge results to head+tail by default) |
| `spool_reap(handle, addresses?, filters?, tool_name?, session?, after?, offset?, limit?, full?, outline?, format?)` | Browse or retrieve addressable nodes from existing saved captures; read-only |
| `respin(session_id, prompt, rebuild?, wait?, wait_timeout?)` | Continue session and wait for result (auto-detects harness) |

The MCP tool `spindle_repair(spool_id, attest_dead)` provides the same
human-attested indeterminate settlement as `spindle repair <spool_id> --attest-dead`.

Both repair entry points refuse unless the owner episode is lock_bound or
accepted, its exact lock inode is released, and the recorded owner and
watchdog are affirmatively dead. Settlement also refuses while the recorded
provider process is observably alive, because it releases the spool's
capacity and a running provider means the work is not over. The attestation
covers the owner, watchdog, and provider; it claims neither cleanup nor a
provider outcome, and the retained spool records an indeterminate
abandonment.

**spin() parameters:**
- `prompt` (required): The task for the agent
- `harness` (optional): "claude-code" (default), "codex", "gemini", "kimi", "antigravity", or a lodged profile name (see [Profiles](#profiles))
- `working_dir` (required): Project directory for every harness
- `permission` (optional): "readonly" (alias "manual"), "careful" (default, = auto), "full", "shard", "careful+shard", "research", "research+shard", "auto", "auto+shard" (readonly/manual cannot be combined with shard intent; `auto` variants are Claude-only; other names map to harness-specific enforcement, and Kimi accepts them for compatibility but has no "careful" approval mode)
- `model` (optional) selects a [harness model](#available-harnesses). Examples include Claude's rolling `sonnet` and pinned `sonnet-5.5`, Codex's rolling `astra` and pinned `6.3-astra` or `6.2-astra`, Gemini's `helium` or `4-helium`, and Kimi Code's `k3.1`. Use `spin_harnesses()` for all aliases. Kimi requires one of six registered subscription IDs after alias resolution.
- `timeout` (optional): Auto-kill after N seconds
- `wait` (default True): Block for the result; False returns an ID immediately
- `wait_timeout` (optional): Stop waiting after N seconds without killing the spool; omitted or `0` means no deadline
- `tags` (optional): Comma-separated tags for organization
- `shard` (optional): Create isolated git worktree (can also use `permission="shard"`)
- `system_prompt` (optional): Custom system prompt for Claude Code
- `allowed_tools` (optional): Override permission profile with explicit tool list
- `research_target` (required for `research` tiers): `site:<id>`, `file:<absolute-path>`, or `dir:<absolute-path>`
- `base_branch` (optional): Branch to fork a shard from (default: detected from the repo)
- `env` (optional): Extra environment variables for the spawned agent
- `skeinless` (optional): Skip SKEIN context injection for shard agents

**respin() parameters:** `session_id` takes a spool ID (preferred) or a raw
provider session ID. `rebuild=True` (Claude Code only) rebuilds a fresh session
from the sanitized transcript instead of resuming; use it for a legacy spool
whose stored result is a background-wait stub. `wait` and `wait_timeout` work as
for `spin`.

### Spool Management (works with all harnesses)

| Tool | Purpose |
|------|---------|
| `spools(include_archived?)` | List live spools, including older ones with preserved shards or outstanding duties. `include_archived=True` adds archived ones |
| `spin_wait(spool_ids?, mode?, timeout?, time?)` | Block until spools complete, or wait for duration |
| `spin_sleep(duration)` | Sleep for a duration (90m, 2h, 30s, HH:MM) |
| `spin_drop(spool_id)` | Cancel by killing process |
| `spool_search(query, field?)` | Search prompts/results |
| `spool_results(status?, since?, limit?)` | Bulk fetch with filters |
| `spool_grep(pattern, spool_id?, context?)` | Regex search results; pass spool_id for line-level matches with context in one result |
| `spool_retry(spool_id)` | Re-run with same params; detached, returns the new ID |
| `spool_peek(spool_id, lines?)` | See partial output while running |
| `spool_info(spool_id)` | Full spool record for debugging |
| `spool_reap(handle, addresses?, filters?, tool_name?, session?, after?, offset?, limit?, full?, outline?, format?)` | Addressable outline and retrieval for saved record/stdout/transcript evidence |
| `spool_dashboard()` | Overview of running/complete/needs-attention |
| `spool_stats()` | Get summary statistics |
| `spin_harnesses()` | List available harnesses, models, and defaults |
| `spool_export(spool_ids, format?, output_path?)` | Export to file |
| `shard_status(spool_id)` | Check shard worktree status |
| `shard_merge(spool_id, keep_branch?, caller_cwd?)` | Merge shard into the main checkout's branch (normally the shard's base, not necessarily master) |
| `shard_abandon(spool_id, keep_branch?, caller_cwd?)` | Discard shard |
| `triage(worktree_path)` | Spin an agent to assess an orphaned worktree and create a SKEIN tender; detached, returns its spool ID |
| `spindle_repair(spool_id, attest_dead)` | Settle an abandoned-custody spool (see above) |
| `spindle_reload(force?)` | Restart the service; drains first unless `force=True` (see [Hot Reload](#hot-reload-mcp-tool)) |

## Storage

Spools persist to `~/.spindle/spools/{spool_id}.json`:

```json
{
  "id": "abc12345",
  "status": "complete",
  "prompt": "...",
  "result": "...",
  "session_id": "...",
  "model": "sonnet",
  "observed_model": "claude-sonnet-5-5",
  "permission": "careful",
  "allowed_tools": "...",
  "tags": ["batch-1"],
  "shard": {
    "worktree_path": "/path/to/worktrees/abc12345-...",
    "branch_name": "shard-abc12345-...",
    "shard_id": "..."
  },
  "pid": 12345,
  "created_at": "2025-11-26T...",
  "completed_at": "2025-11-26T..."
}
```

## Service commands

```bash
spindle install-service  # Install background service (systemd; launchd on macOS)
spindle start            # Start via systemd (or background if no service)
spindle reload           # Drain (wait for spools to finish), then restart
spindle reload --force   # Restart immediately, interrupting in-flight spools
spindle status           # Health of the service on this port
spindle doctor           # Diagnose this install (see Install, above)
spindle serve --http     # Run MCP server directly
```

### Background Service

For persistent background operation:

```bash
# Install and enable the service (Linux or macOS)
spindle install-service

# Start it
spindle start
```

**Linux**: Writes a systemd user service to `~/.config/systemd/user/spindle.service`

**macOS**: Writes a launchd plist to `~/Library/LaunchAgents/com.spindle.server.plist` and loads it immediately. The launchd path is not tested extensively; reports and fixes are welcome.

The generated unit bakes in the current `PATH`, `SPINDLE_PORT`, and
`SPINDLE_HOME`. `PATH` matters: a systemd user unit otherwise starts with a
minimal one and cannot find `claude`/`codex`/`gemini`, which shows up much later
as a spool that fails at spawn.

Because that `PATH` is a snapshot, it goes stale — installing a harness
somewhere new, or a node upgrade relocating `codex`, leaves the service unable
to find what your shell finds fine. `spindle doctor` compares the two and says
so, naming the service. The fix is to re-run `install-service --name <name>
--port <port> --force` from a shell with the right `PATH`, then
`spindle reload --name <name>`.

`install-service` never replaces an existing service file without `--force`.
With `--force` it always copies the old file aside first, as
`<name>.service.bak-<timestamp>`, and says where: a regenerated unit is built
from the command line, so anything hand-added to the old one would otherwise be
lost. A file without spindle's marker (one you wrote, or an example you copied
and edited) is replaced the same way; the marker only changes the message.

Then `spindle reload` restarts the service to pick up code changes.

### Two installs on one machine

A released wheel and a working checkout can serve at once, as long as the second
gets its own service name, port, and spool store:

```bash
SPINDLE_HOME=~/.spindle-release spindle install-service --name spindle-release --port 8042
spindle start --name spindle-release
spindle doctor --port 8042
```

`spindle status` and `spindle doctor` compare the version and package path the
service reports at `/health` against the CLI that is asking. A service that is a
different install, or the same install running older code, is reported as such
rather than counted as healthy — so a fresh install cannot mistake an existing
service for its own. Point either command at a specific service with `--port`,
or set `SPINDLE_PORT` once in the environment.

### Windows

Windows is not supported. Use WSL2.

### WSL

In WSL2 with systemd enabled, `spindle install-service` works like native Linux. If systemd isn't enabled, you'll get instructions to enable it or run manually.

### Hot Reload (MCP tool)

From within Claude Code, call `spindle_reload()` to pick up code changes. By
default it drains first: it returns immediately and restarts in the background
once no spools are running or pending, so in-flight agents finish cleanly. New
spins are still accepted while draining; the restart happens at the next idle
moment. Pass `force=True` to restart immediately (the old behavior), which may
interrupt in-flight spools and leave them to orphan recovery on the next boot.
If both the logical owner and its containment watchdog died before either could
publish cleanup proof, an unforced reload refuses with the affected spool ID
instead of waiting forever or inventing a terminal result. `--force`/`force=True`
still bypasses that refusal and may interrupt other live spools.

## Configuration

Environment variables:

| Variable | Default | Description |
|----------|---------|-------------|
| `SPINDLE_HOME` | `~/.spindle` | Spool store (`$SPINDLE_HOME/spools`) and lodged profiles |
| `SPINDLE_PORT` | `8002` | Port used by `serve --http`, `status`, and `doctor` |
| `SPINDLE_HOST` | `127.0.0.1` | Host used by the same |
| `SPINDLE_MAX_CONCURRENT` | `15` | Maximum concurrent spools |
| `SPINDLE_CLAUDE_STREAM_DRIVER` | enabled | Claude stream driver; set to `0`, `false`, `no`, or `off` for the legacy one-shot rollback path |
| `SPINDLE_UNSPOOL_MAX_CHARS` | `50000` | Results longer than this are truncated to head+tail by `unspool()` |
| `SPINDLE_UNSPOOL_HEAD_CHARS` | `12000` | Chars kept from the start of a truncated result |
| `SPINDLE_UNSPOOL_TAIL_CHARS` | `12000` | Chars kept from the end of a truncated result |
| `SPINDLE_SPOOL_RETENTION_HOURS` | unset (keep everything) | Optional limit in hours after creation before a finished spool's record and captures are deleted, archived ones included. Spools still running, holding a preserved shard, or owing cleanup are kept regardless. When the record is absent, `Unknown spool_id` and respin's `No spool found for handle` messages name the configured limit or say none is set. Reap returns structured diagnostics such as `empty_store` and `unknown_spool`. |

Storage location: `~/.spindle/spools/`, or `$SPINDLE_HOME/spools/` when set.
The optional `$SPINDLE_HOME/env` file supplies child-process environment
variables to CLI, stdio MCP, and HTTP MCP launches with the precedence described
under [Secret resolution](#secret-resolution).
The spool store must be on a persistent local filesystem. Network and
distributed filesystems (such as NFS, SMB/CIFS, and CephFS), network-backed
FUSE or object-storage mounts, VM shared folders, container writable overlay
layers, and ephemeral filesystems such as tmpfs are unsupported because they
may not preserve Spindle's locking, inode-identity, and crash-durability
assumptions. In a container, bind-mount a directory from a local host
filesystem; in WSL, keep the store in the Linux filesystem rather than under
`/mnt/c`. The filesystem research behind this list is in
[docs/research/](docs/research/).

`spindle doctor` reports the store it resolved, whether it is writable, and
whether its existing ownership artifacts are healthy. It does not verify the
filesystem semantics above.

## How It Works

1. **spin()** reserves a spool record in `~/.spindle/spools/` and starts a
   detached per-spool owner process (`spindle_owner.py`) under a watchdog that
   contains the spool's processes if the owner crashes
2. The owner runs the harness CLI (claude, codex, gemini, or kimi) with the
   prompt, writes its output beside the record, stops it at its timeout, and
   records how it ended. Claude runs under a stream driver
   (`spindle_claude_driver.py`) that keeps the session open while background
   tasks the agent started are still pending
3. A per-store supervisor process (`spindle_supervisor.py`) reconciles running
   spools and finalizes each from its owner's evidence; it exits a few seconds
   after the store goes idle
4. MCP `spin` and `respin` wait for that final record and return the result,
   unless `wait=False`. **unspool()** reads a spool's saved result at any time
   and never waits; **spool_reap()** builds an ephemeral addressable view from
   the same record and capture files without a second transcript store or index
5. Records persist as JSON files, so results stay readable across server
   restarts until cleanup removes them (see Limits). A spool that finished,
   owes nothing and has not changed for a week moves with its output into
   `~/.spindle/spools/archive/<id>/`. Capacity and recovery checks scan the
   live store. With a retention limit set, cleanup also scans archived records
   for expiry. Every tool that takes a spool ID
   still finds an archived spool; `spools()` lists it only with
   `include_archived=True`

For shards:
1. A git worktree is created with a new branch
2. The agent runs inside that worktree
3. After completion, merge back with `shard_merge()` or discard with `shard_abandon()`

## Limits

- Max 15 concurrent spools (configurable via `SPINDLE_MAX_CONCURRENT`)
- Finished spools are kept until removed (after a week untouched they move to the archive); set `SPINDLE_SPOOL_RETENTION_HOURS` to delete them after that many hours
- If a spool's owner and watchdog both die before publishing cleanup proof,
  Spindle does not guess an outcome: `spindle doctor` lists the spool, and
  `spindle repair <spool_id> --attest-dead` settles it as `abandoned`

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for development setup and guidelines.

## License

MIT - see [LICENSE](LICENSE).
