# Multi-Harness Architecture Guide

## Overview

Spindle's multi-harness architecture allows you to delegate tasks to different AI agent backends while using a unified API. This gives you the flexibility to choose the right tool for each task based on performance, capabilities, and cost requirements.

## Architecture

Spindle abstracts the underlying AI agent implementation through a "harness" layer. Each harness wraps a specific CLI tool (Claude Code, Codex CLI, etc.) and provides:

- Unified spawn/unspool/respin API
- Automatic harness detection from spool metadata
- Session continuity across respin operations
- Transparent integration with Spindle's spool management

```
┌──────────────────────────────────────────────────────────────────────────────┐
│                           Spindle MCP Server                                 │
│  ┌────────────────────────────────────────────────────────────────────────┐  │
│  │              Unified API (spin/unspool/respin/spin_harnesses)          │  │
│  └────────────────────────────────────────────────────────────────────────┘  │
│       ▼                ▼                ▼                ▼                   │
│  ┌──────────┐  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐        │
│  │  Claude  │  │    Codex     │  │    Gemini    │  │     Kimi     │        │
│  │  Harness │  │    Harness   │  │    Harness   │  │    Harness   │        │
│  └──────────┘  └──────────────┘  └──────────────┘  └──────────────┘        │
│       ▼                ▼                ▼                ▼                   │
│  ┌──────────┐  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐        │
│  │claude CLI│  │  codex CLI   │  │  gemini CLI  │  │  kimi        │        │
│  └──────────┘  └──────────────┘  └──────────────┘  └──────────────┘        │
└──────────────────────────────────────────────────────────────────────────────┘
```

## Available Harnesses

### Claude Code (Default)

**CLI:** `claude` (Anthropic's Claude Code CLI)
**Models:** Claude Fable, Opus, Sonnet, Haiku (Fable 5.2, Opus/Sonnet/Haiku 5.5 on direct Anthropic as of 2026-12-18, subject to provider overrides)
**Strengths:** Complex reasoning, architecture design, code review

The Claude Code harness is Spindle's default and most capable option. It excels at:
- Deep code understanding and refactoring
- Architectural decisions and design
- Complex multi-file changes
- Thorough code review and analysis

**Usage:**
```python
# Explicit
spin("Refactor auth to use dependency injection", harness="claude-code", working_dir="/project")

# Implicit (default)
spin("Refactor auth to use dependency injection", working_dir="/project")
```

### Codex CLI

**CLI:** `codex` (OpenAI's Codex CLI)
**Models:** GPT-6.2 Sol (`sol`, `codex`, default), GPT-6.3 Astra (`astra`), GPT-6.1 Terra (`terra`, requires Codex >=0.159.0), GPT-6 Luna (`luna`) and GPT-Reserve (`reserve`).
**Strengths:** Speed, quick edits, prototyping

On a fresh spin, `astra` tracks Spindle's current Astra release. Pin 6.3 with
`6.3` or `6.3-astra` and 6.2 with `6.2` or `6.2-astra`. Full model IDs still
work as inputs, including after removal of the `5` and `5-mini` shortcuts.
See [Codex model selection](CODEX_SETUP.md#model-selection) for account limits
and the ChatGPT-specific handling of `gpt-5.6`.

The Codex harness prioritizes speed over depth. Ideal for:
- Quick bug fixes and simple edits
- Rapid prototyping and exploration
- Running many parallel tasks
- Time-sensitive operations

**Usage:**
```python
spin(prompt="Add error handling to process_data()", harness="codex", working_dir="/path/to/project")
```

**Important:** `working_dir` is required for Codex, as for every harness.

**Claude model aliases:**
- `"haiku"` / `"sonnet"` / `"opus"` / `"fable"` → passed through as the CLI's rolling "latest of this tier" alias (provider-dependent; never pinned by Spindle)
- `"fable-5.2"` → `claude-fable-5-2`, `"sonnet-5.5"` → `claude-sonnet-5-5`, `"haiku-5.5"` → `claude-haiku-5-5`
- `"fable-5.1"` → `claude-fable-5-1`, `"opus-5.5"` → `claude-opus-5-5`, `"sonnet-5"` → `claude-sonnet-5`, `"haiku-4.5"` → `claude-haiku-4-5`
- `"fable-5"`, `"opus-5"`, `"opus-4.8"`, `"opus-4.7"`, `"opus-4.6"`, `"sonnet-4.6"` → the corresponding legacy ids (still served)
- No model specified → `sonnet`
- Any other string passes through to the CLI as-is

### Gemini CLI

**CLI:** `gemini` (Google's Gemini CLI)
**Models:** Gemini Helium, Gemini 4 Helium/Carbon/Neon/Hydrogen, Gemini 4 Argon (redirected to Carbon for existing projects), 3.8 Flash, 3.1 Pro Preview (default), 3.5 Flash-Lite, and explicit older aliases
**Strengths:** Generous free tier, good for quick tasks

The Gemini harness uses Google's Gemini CLI in headless mode. It's a full agent with tool use, file access, and multi-step reasoning. Auth is handled by the CLI (Google account login or API key).

**Usage:**
```python
spin(prompt="Summarize this codebase", harness="gemini", working_dir="/path/to/project")
```

**Model aliases:**
- `"helium"` → `gemini-helium` (Google's general-use recommendation)
- `"4-helium"` → `gemini-4-helium` (a separate catalog ID)
- `"carbon"` / `"4-carbon"` → `gemini-4-carbon`
- `"neon"` / `"4-neon"` → `gemini-4-neon`
- `"hydrogen"` / `"4-hydrogen"` → `gemini-4-hydrogen`
- `"argon"` / `"4-argon"` → `gemini-4-argon`. Since December 15, 2026, Google routes existing projects to Carbon at Carbon rates and rejects new projects.
- `"flash"` / `"video"` / `"3.8-flash"` → `gemini-3.8-flash`
- `"pro"` / `"3-pro"` → `gemini-3.1-pro-preview` (3 Pro Preview has shut down)
- `"3.1-pro"` → `gemini-3.1-pro-preview`
- `"flash-lite"` / `"3.5-flash-lite"` → `gemini-3.5-flash-lite`
- `"2.5-pro"` and `"2.5-flash"` retain the 2.5 request IDs. Since December 1, 2026, Google routes them to 3.8 Flash and 3.5 Flash-Lite respectively. Only prior users can request `"2.5-flash-lite"`.
- Google redirects `"3.5-flash"` to 3.6 Flash and `"3.7-flash"` to 3.8 Flash. Spindle sends the original IDs.
- No model specified → `gemini-3.1-pro-preview`; Spindle selects it explicitly
- Any other string passes through to the CLI as-is

**Important:** Gemini requires `working_dir` to be specified. Auth via `gemini` interactive login or `GEMINI_API_KEY` env var.

For native video, use `spin("Describe @clip.mp4", harness="gemini", model="video", working_dir="/path/to/clips")`.
Gemini CLI 0.39.1 attaches the video bytes; Spindle does not extract frames.
See [video setup, trust, and limits](GEMINI_VIDEO.md).

### Kimi Code CLI 2.x

**CLI:** `~/.kimi-code/bin/kimi`, falling back to `kimi` on PATH. The old `kimi-cli` 1.x binary is no longer selected.
**Provider:** `managed:kimi-code` at `https://api.kimi.ai/coding/v1`, using Kimi Pro login in `~/.kimi-code` (or `KIMI_CODE_HOME`).

The harness runs `kimi -p PROMPT --output-format stream-json -m MODEL` with the requested working directory as process cwd. Prompt mode automatically permits tools, **including a shell**, subject to configured deny rules. Mill must not treat this harness as unable to execute shell commands. No `--print`, `--yolo`, `--auto`, `--thinking`, or `-w` flag is passed. Model capabilities control thinking. Spindle prepends `system_prompt` to the user prompt; it does not override the CLI's system message or mutate global configuration.

The stored result is the last assistant answer, excluding tool-call preambles, tool output, thinking, and resume hints. Exit failures and missing answers become spool errors. Spindle captures `session.resume_hint.session_id`, then uses `--session ID` for `respin`; 1.x sessions are refused with a fresh-spin instruction. Timeout and drop retain Spindle's owner/process cleanup.

**Model aliases:**

- Default / `latest` / `thinking` / `k3.1` / `k3.1-pro`: `kimi-code/k3.1-pro`.
- `code`: `kimi-code/kimi-for-coding` (K2.8 Preview). Standard K2.7 Code is absent from the subscription.
- `k3` → `kimi-code/k3` and `k3-256k` → `kimi-code/k3-256k`. Both are retiring. The cutoff remains unconfirmed, so Spindle keeps both pins without substitution.
- `highspeed` / `k3.1-pro-highspeed`: `kimi-code/k3.1-pro-highspeed`.
- `k2.7-code-highspeed`: `kimi-code/kimi-for-coding-highspeed` (K2.7 Code Highspeed at verification time). The server can re-point this unversioned ID.
- `k2.6`, `k2.7`, `k2.7-code`: unavailable on this subscription; fail before launch, without substitution.

Full `kimi-code/` IDs must belong to the six verified catalog IDs and be registered with their matching model IDs and `managed:kimi-code` provider in Code's config. Missing, malformed, mismatched, and unknown registrations fail before slot reservation. Old `moonshot-ai/` IDs are refused so this harness cannot silently use the prepaid account. See [migration evidence](KIMI_CODE_2.md).

Every launch except `full` without shard intent retains Spindle's bwrap boundary described below. Shared permission names do not narrow tool powers inside that boundary; `readonly` is a compatibility label, not an enforced read-only mode. Bubblewrap is required for contained launches.

The December 18, 2026 audit confirmed that both Helium IDs advertise
`generateContent`. Gemini's default stays on 3.1 Pro Preview pending CLI
validation. The Pro aliases explicitly select that release independently of
the default. The November 20 Kimi Code migration superseded the prepaid aliases.
Profile discovery includes each profile's `model_aliases` as `models`; profiles
without aliases advertise an empty object. This does not modify lodged profiles.
See [refresh evidence and retained pins](MODEL_REFRESH_2026_12_18.md).

## Unified API

All harnesses use the same API surface, making them interchangeable:

### spin()

MCP `spin` blocks by default and returns `{spool_id, status, result}`. `respin`
uses the same default. Pass `wait=False` for an immediate ID, then `spin_wait`
for completion; use this for every launch in a parallel batch. Headless clients
wait in-band. The CLI and synchronous Python helpers remain detached.

`working_dir` is required for all harnesses. `wait_timeout` limits only the wait;
`timeout` kills the agent. See [result shapes and recovery](../README.md#basic-launch-and-receive-the-result)
for budgeting, tags, cancellation, and reconnecting after reload.

Launch detached agents with any harness:

```python
# Claude Code (default)
spool_id = spin("Complex refactoring task", wait=False, working_dir="/project")

# Codex
spool_id = spin(prompt="Quick edit task", harness="codex", working_dir="/path/to/project", wait=False)
```

**Common parameters (work with all harnesses):**
- `prompt` - The task description
- `working_dir` - Required project directory for every harness
- `wait` - True waits for the result; False returns the ID immediately
- `wait_timeout` - Optional wait deadline, which does not stop the spool
- `harness` - "claude-code", "codex", "gemini", "kimi", "antigravity", or a lodged profile name (use `spin_harnesses()` to discover)
- `model` - Model to use (harness-specific)
- `timeout` - Auto-kill after N seconds
- `tags` - Organization tags

**Claude-specific parameters:**
- `permission` - "readonly" (alias "manual"), "careful" (default, = auto), "full", "shard", "careful+shard", "research", "research+shard", "auto", "auto+shard" (readonly/manual cannot be combined with a shard — rejected however the shard intent arrives: readonly+shard/manual+shard, or readonly/manual with shard=True)
- `shard` - Auto-create git worktree
- `system_prompt` - Custom system instructions
- `allowed_tools` - Explicit tool permissions

**Codex-specific parameters:**
- `working_dir` - Required project directory
- `sandbox` - Derived from permission parameter

**Gemini-specific parameters:**
- `working_dir` - Required project directory
- `system_prompt` - Prepended to prompt (Gemini CLI has no separate system prompt flag)

**Kimi-specific parameters:**
- `working_dir` - Required project directory
- `system_prompt` - Prepended to prompt
- `permission` - Shared Spindle compatibility input, not a Kimi approval mode.
  Shared labels do not narrow its in-box powers; research adds an output target,
  shard substitutes a worktree, and `full` without shard intent opts out.

### unspool()

Get results from any harness - automatically detects which harness the spool used:

```python
result = unspool(spool_id)  # Works for all harnesses
```

The harness is stored in the spool metadata and automatically loaded when you call unspool.

### respin()

Continue a conversation with any harness:

```python
# Initial task finishes before continuing
completion = spin("Write a CSV parser", harness="codex", working_dir="/project")

# Continue using its spool ID (the harness and session are resolved internally)
next_completion = respin(completion["spool_id"], "Add validation to the parser")
```

Session continuity is harness-aware - Spindle remembers which harness was used and routes the respin call appropriately.

## Performance Comparison

| Metric | Claude Code | Codex CLI | Gemini CLI | Kimi CLI |
|--------|-------------|-----------|------------|----------|
| Code understanding | Excellent | Good | Good | Good |
| Reasoning depth | Deep | Moderate | Good (3.1 Pro) | Excellent (K3.1 Pro) |
| Best for | Complex tasks | Quick edits | Fast general work | Fast reasoning tasks |
| Cost per task | Higher | Lower | Free tier available | Varies by plan |

**Rule of thumb:** Use Claude for deep thinking, Codex for typing, Gemini for a fast free option, Kimi for fast reasoning with thinking mode.

## Automatic Harness Detection

Spindle stores the harness type in spool metadata, enabling automatic detection:

```json
{
  "id": "codex-abc12345",
  "harness": "codex",
  "prompt": "...",
  "session_id": "xyz-789",
  ...
}
```

When you call `unspool()` or `respin()`, Spindle:
1. Reads the spool metadata
2. Checks the `harness` field
3. Routes to the appropriate harness implementation
4. Returns results in a unified format

This means you can work with spools without remembering which harness created them.

## Session Continuity

Use `respin()` for session continuity with Claude Code, Codex, Gemini or Kimi.
Antigravity stores its conversation ID for inspection. A retry starts a new
Antigravity conversation with the saved launch policy.

**Claude Code:**
- Uses `--resume <session_id>` flag
- Reports the provider error if the upstream session is unavailable or expired
- Keeps the saved transcript available for manual reconstruction in a new conversation

**Codex:**
- Uses `codex exec resume <session_id>`
- Session IDs extracted from JSON output
- Preserves conversation state

**Gemini:**
- Uses `gemini --resume <session_id>` flag
- Session IDs extracted from JSON output

**Kimi:**
- Uses `kimi --session <session_id>`
- Session IDs captured from `session.resume_hint` and stored in spool metadata

## Choosing the Right Harness

### Use Claude Code for:

✅ **Complex refactoring**
```python
spin("Refactor the auth module to use a plugin architecture", working_dir="/project")
```

✅ **Architecture decisions**
```python
spin("Design a caching layer for the API with Redis", working_dir="/project")
```

✅ **Code review and analysis**
```python
spin("Review the payment processor for security issues", working_dir="/project")
```

✅ **Multi-file changes**
```python
spin("Add logging throughout the application", permission="shard", working_dir="/project")
```

### Use Gemini for:

✅ **Fast general tasks with free tier**
```python
spin("Explain this error message", harness="gemini", working_dir="/app")
```

✅ **Quick code generation**
```python
spin("Generate a JSON schema for the user API", harness="gemini", working_dir="/app")
```

✅ **Parallel research tasks** (generous rate limits)
```python
spin("Summarize the test coverage", harness="gemini", working_dir="/app", model="flash")
```

### Use Codex for:

✅ **Quick bug fixes**
```python
spin("Fix the off-by-one error in line 42", harness="codex", working_dir="/app")
```

✅ **Simple implementations**
```python
spin("Add a helper function to validate email addresses", harness="codex", working_dir="/app")
```

✅ **Rapid prototyping**
```python
spin("Create a basic REST API for user CRUD", harness="codex", working_dir="/app")
```

✅ **Parallel batch work** (faster = more throughput)
```python
# Launch 10 quick edits in parallel
ids = [spin(task, harness="codex", working_dir="/app", wait=False) for task in quick_tasks]
spin_wait(",".join(ids))
```

### Use Kimi for:

✅ **Complex reasoning at speed** (thinking mode)
```python
spin("Analyze this race condition and propose a fix", harness="kimi", working_dir="/app")
```

✅ **Deep code analysis**
```python
spin("Review this module for subtle bugs", harness="kimi", working_dir="/app", model="thinking")
```

✅ **Coding tasks**
```python
spin("Add input validation to the API endpoints", harness="kimi", working_dir="/app", model="code")
```

## Sandbox and Permission Models

### Claude Code Permissions

Claude maps each tier to a `--permission-mode` (and, for the tight tier, an `--allowedTools` allowlist):

- **readonly** (alias **manual**) - the one tight, no-exec tier: Read, Grep, Glob, safe bash (ls, cat, git status/log/diff). `acceptEdits` + an allowlist; no python, no find, no write.
- **careful** (default) - now an alias of **auto**: `--permission-mode auto`, no allowlist. Claude Code vets each tool call server-side on intent. (Previously a Bash allowlist that gated capability on command phrasing rather than security; `auto` removes that gate.)
- **full** - No restrictions (`bypassPermissions`)
- **shard** - Full permissions + isolated git worktree (`bypassPermissions` inside the bwrap-contained shard)
- **careful+shard** - `auto` semantics + worktree (`bypassPermissions` inside the bwrap-contained shard)
- **readonly+shard / manual+shard** - rejected: the readonly/manual tier has no write tools, so a shard (isolated worktree for changes) is incoherent; use careful+shard or shard for isolated write work
- **auto** / **auto+shard** - explicit aliases of the careful default
- **research** - WebFetch/WebSearch/curl/jq enabled; no python/find/Write/Edit; requires `research_target` (site:, file:, or dir: prefix)
- **research+shard** - research tools + isolated git worktree

Example:
```python
spin("Analyze code", permission="readonly", working_dir="/project")
spin("Fix bug", permission="careful", working_dir="/project")  # Default
spin("Refactor module", permission="shard", working_dir="/project")  # Isolated worktree
spin(
    "Research deepseek pricing",
    permission="research",
    research_target="site:spindle-development",
    working_dir="/project",
)
```

### Codex Sandbox Policies

Codex uses OpenAI's sandbox policies, mapped from Claude permissions:

Every codex spool except research is launched with an explicit `--sandbox` tier, mapped from Claude permissions:

- `permission="readonly"` → `--sandbox read-only`
- `permission="careful"` → `--sandbox workspace-write`
- `permission="full"` → `--sandbox danger-full-access`
- `permission="shard"` → `--sandbox workspace-write` (the `spindle spin` CLI maps `shard` to `danger-full-access`)
- `permission="research"` → no `--sandbox`; a `spindle-research-<id>` permissions profile instead (a fresh name per launch): the filesystem is read-only except a `file:`/`dir:` target's directory, and the network is on so `skein post` and `curl` work (no bwrap; codex's own sandbox only)
- `permission="research+shard"` → the same profile + isolated worktree, inside the bwrap wrapper; nothing in the worktree is writable (see [CODEX_SETUP.md](CODEX_SETUP.md#codex-in-shards))

Every tier except `danger-full-access` also gets `-c approval_policy=never`, so a command the
sandbox denies cannot be approved again outside it by an approval setting in
`~/.codex/config.toml`. A command matching a saved codex `allow` rule still runs outside the
sandbox (see [CODEX_SETUP.md](CODEX_SETUP.md#saved-allow-rules)). In a non-research shard at
`workspace-write`, codex's own writable roots are the worktree root, `/tmp`, `$TMPDIR` and the
git metadata Spindle's bwrap wrapper makes writable; a research shard's only writable path is
its target's directory. A shard spool whose codex sandbox cannot start inside the wrapper is
refused (see [Codex Sandbox Enforcement](#codex-sandbox-enforcement)).

The mapping happens automatically in `_codex_spin_sync()`, and the tier that was actually
passed is stored on the spool record as `sandbox` (alongside the requested `permission`).

### Antigravity Permissions and Runtime

Antigravity runs the official `agy` in embedded headless mode. The launch
policy and stream parser are based on agy 1.6.1. The Spindle
service's user must already be signed in with a personal Google account.
Spindle verifies `agy login --status` in the worker's launch context. Every
invocation supplies `useG1Credits: false` as a temporary setting and selects the
default account provider. Spindle filters API keys, Cloud billing variables
and provider overrides from the worker environment. Launches using the
interactive settings refuse an explicit alternate provider in that file.
Use `agy models` to check the account's model catalog. [CLI reference](https://antigravity.google/docs/cli/reference/)

- `careful` pins Google's auto mode and the terminal sandbox. Google's
  evaluator can approve commands to run outside the terminal sandbox. Use trusted working
  directories and review their agent customizations and integrations.
- `readonly` and `manual` add a Bubblewrap filesystem boundary. The workspace
  and host filesystem are mounted read-only. Shell reads remain available.
- `research` uses auto mode and permits public URL reads. The same outer
  boundary grants writes only at the selected output path and the private
  runtime mounts. A `dir:` target grants that directory tree. A `file:` target
  grants the file itself, creating an empty file if needed. Write it in place
  because the parent directory stays read-only. A `site:` target posts
  through SKEIN. Ask ordinary auto review to assess SKEIN commands that need
  the host Python installation and local network. An attempt inside the
  terminal sandbox can fail with `ModuleNotFoundError`.
- `shard` and `careful+shard` add the outer boundary around the worktree and
  the Git paths needed for commits. `research+shard` grants only its research
  output and private runtime writes. Spindle tests Bubblewrap and the Linux
  namespace prerequisites in the launch context before running agy.
- `full` without a shard passes `--dangerously-skip-permissions` and disables
  agy's terminal sandbox. A `full` request with shard intent uses auto mode,
  agy's terminal sandbox and the outer worktree boundary.

Contained workers get a private tmpfs at the Antigravity CLI data directory
and private `/tmp` and `/run`. The shared IP network and resolver still work,
including loopback access for SKEIN. A syscall filter blocks new Unix sockets,
including Linux abstract sockets. The supplied D-Bus address reaches a
short-lived, authenticated loopback relay and an `xdg-dbus-proxy` socket
mounted in private `/run`. The filter permits Secret Service session and lookup
methods and limits secret reads to agy's existing Google OAuth
item in the login collection. The relay answers the CLI's unlock requests for
that item and its collection locally. This requires an existing unlocked login
keyring, `gdbus` and `libseccomp.so.2`. Spindle checks the official CLI's login
status before executing the model command. A failed check fails the launch.
The nonce and relay are private to the contained launch, but a process that
the CLI itself approves to run outside its terminal sandbox can read that
launch's credential runtime and use the shared network. This is why the outer
Spindle boundary remains in force for readonly, research and shard tiers.

Spindle checks each writable bind in the mounted namespace before executing
agy. Files must have one hard link. A directory containing a multiply linked
file, a special file or a nested mount is refused. The worker cannot create
hard links across the mount boundary. Keep host-side changes that could
introduce new aliases out of active grants.

Antigravity launches require a store supervisor that advertises support for
Antigravity result convergence. The launch is refused before reservation if
the occupied store is using an older supervisor.

Spindle captures agy's stream and requires a successful final response and a
clean process exit. Explicit tool permission refusals fail the spool even on
exit 0. Spindle stores the conversation ID as `session_id` and copies the
reported `input_tokens`, `output_tokens`, `thinking_tokens`,
`cache_read_tokens` and `total_tokens` into `cost`, including failed runs
when the counts are available. If an interrupted run has no final usage,
Spindle totals the usage from completed assistant steps already captured.
Inspect captured events with `spindle reap`.
Contained history is disposable, so Spindle rejects Antigravity respins. Use a
fresh `spin()` or `spool_retry()` with the original task context instead.
[Headless output](https://antigravity.google/docs/cli/headless/)

### Kimi Filesystem Containment

Kimi Code's `-p` mode auto-approves its tools, so Spindle treats the harness as
fully autonomous inside an external filesystem box. The six writable host
data paths under `KIMI_CODE_HOME` are `sessions/`, `locks/`, `credentials/`,
`oauth/`, `logs/`, and `session_index.jsonl`. The CLI's binary, config, hooks,
plugins, and MCP declarations stay read-only. Projects and caches that the CLI
needs to rewrite live in private storage.

- default/shared `careful` input: working directory plus the six Kimi data paths
- `readonly` / `manual`: same box; these labels do not restrict tools in prompt mode
- `research`: same box plus the explicit file/directory output target
- `shard` / `careful+shard`: shard worktree plus the six Kimi data paths; external
  Git metadata remains read-only, so changes are left for the caller to inspect,
  commit inside the worktree, and then merge with `shard_merge`
- `full` without shard intent: no bwrap and no filesystem containment
- `full` with shard intent: shard box; shard intent always wins
- `research+shard`: shard box plus the explicit research output target
- `auto` / `auto+shard`: rejected as Claude-only Spindle profile names; distinct from Kimi's internal auto mode

`spool_retry` is a fresh rerun. A Kimi shard retry creates a fresh contained
worktree; the original failed worktree remains available for inspection or
recovery.

The shared `careful` string remains an API compatibility input. It is not a
claim about Kimi's behavior. Each spool records the actual boundary, execution
directory, and writable paths. `respin` recomputes the narrow write set and
refuses if a recorded path has been substituted or would widen. Spindle relays
termination to the contained CLI so it can release its session lock.

Writable paths may be located beneath `/tmp`, but cannot equal or replace the
sandbox's reserved mounts (`/`, `/tmp`, `/dev`, `/proc`, `/run`, or `/sys`).
For example, use `dir:/tmp/report-output`, not `file:/tmp/report.md`. With shard intent,
`KIMI_CODE_HOME` must be absolute so the same state path is preflighted before
the worktree is created and used after launch.

Contained launches neutralize dynamic-loader and shell-startup hooks before the
outer wrapper runs (`LD_*`, `DYLD_*`, `BASH_ENV`, `ENV`, `SHELLOPTS`,
`BASHOPTS`, `BASH_FUNC_*`, `PS4`, `BASH_XTRACEFD`, `GCONV_PATH`, `LOCPATH`,
and `NLSPATH`). Ordinary Kimi configuration and secret environment variables
remain available inside the boundary. `full` without shard intent is
uncontained and does not apply this sanitization.

## Codex Sandbox Enforcement

Codex does **not** need kernel Landlock. It sandboxes with its own vendored bubblewrap plus
seccomp (`--use-legacy-landlock` is a fallback for older codex builds), so `--sandbox` is
passed on every non-research launch (research passes a permissions profile instead) and
enforces on pre-5.13 kernels. Verified 2026-07-16 on kernel 5.4
against codex-cli 0.125.0: a `read-only` spool cannot write even inside its own cwd, and a
`workspace-write` spool can write inside cwd but not to `$HOME`.

Three traps to know about, each of which silently disables enforcement while leaving the
command line looking correct:

**`--full-auto` overrides `--sandbox`.** It is an alias carrying its own tier and it wins
regardless of flag order. `codex exec --full-auto --sandbox read-only` reports
`sandbox: workspace-write [workdir, /tmp, $TMPDIR]` and happily writes outside the
workspace. Spindle therefore never passes it; `codex exec` is already non-interactive
without it.

**An approval setting can re-run a denied command outside the sandbox.** `codex exec`
defaults to `approval: never`, but only while `~/.codex/config.toml` names no automatic
reviewer. With `approval_policy = "on-request"` and `approvals_reviewer = "auto_review"`, a
read-only spool asked to escalate commands the sandbox had blocked, and a reviewer model ran
them unsandboxed. Spindle therefore pins `-c approval_policy=never` on every restrictive
tier, spin and respin alike. Under `never`, codex 0.154 rejects an escalation request
(`approval policy is Never; reject command`) and never retries a denied command
unsandboxed. `danger-full-access` has no sandbox to escape, so it keeps the operator's
approval settings. The pin does not cover a command that matches a saved codex `allow` rule:
codex runs that command outside its sandbox at any approval policy (see
[CODEX_SETUP.md](CODEX_SETUP.md#saved-allow-rules)).

**Enforcement is not guaranteed and is not a property of the version string.** A
`sandbox_mode` in `~/.codex/config.toml` can override `--sandbox`, and the vendored sandbox
can fail to spawn — either way a read-only spool may run with no write boundary while the
command line and the spool record still say read-only. The *same* codex version has been
observed both enforcing and failing open, so a version allow/deny list cannot capture it.

Spindle therefore decides by **behavior, not version**. `_codex_sandbox_enforces()` probes
the resolved binary once (cached per path/version/mtime for the process lifetime) using
codex's no-model `codex sandbox` subcommand under read-only: it runs a shell command that
tries to write inside a scratch cwd and checks the write was blocked. It adds no model call
and is off the per-spool hot path. When a **restrictive** tier (`read-only` /
`workspace-write`) is requested and the probe reports the sandbox is not enforcing, the
launch is **refused** — `_codex_spin_sync`/`_codex_respin_sync` return an error and persist a
spool with `status: "error"` and a `sandbox_error` field (visible via `unspool`/`spool_info`)
rather than silently running unsandboxed. `danger-full-access` (the `full` tier) asks for no
sandbox, so it is never probed and never refused. Each spool still records the resolved
`codex_bin` and `codex_version` for provenance, but they no longer gate anything.

**Inside a shard, codex's sandbox must also be able to start.** On Linux it runs inside
Spindle's bwrap wrapper, and codex 0.154 masks `.git`, `.agents` and `.codex` under every
writable root it is given, mounting an empty read-only directory where one is missing. bwrap
must create that mount point, so every codex writable root has to be writable in the
wrapper too. Spindle grants codex exactly the git paths the wrapper binds
(`<repo>/.git/worktrees/<name>`, `objects`, `refs/heads`, `logs/refs/heads`) plus the
worktree root, and pins `sandbox_workspace_write.writable_roots` to that list. Before each restrictive shard launch,
spin or respin, it runs one no-model `codex sandbox` command through that same wrapper with
the same settings, and refuses the spool if the command did not run, quoting the reason.
That check fails closed: no marker, an error or a timeout all refuse.

**The research tiers run a permissions profile, probed the same way.** codex's `read-only`
sandbox blocks all network, loopback included, so a research spool on it could not
`skein post` to its site. Research tiers therefore pass no `--sandbox`; they select a
`spindle-research-<id>` profile on the command line (read the whole filesystem, write only a
`file:`/`dir:` target's directory, network on, approval never). The name is fresh for each
launch, so a same-named `[permissions.*]` table in config.toml cannot merge writable paths
into it, and the target is a scoped literal entry, so brackets or other glob characters in
its path work. The enforcement probe has a research variant: under such a profile, with a
probe-only directory as its one writable path, the write to the probe's cwd must be refused
and the write to that directory must land, and on Linux the sandboxed command's mount table
must show no writable mount beyond that directory and what codex's plain read-only sandbox
already has. A codex that ignores or widens the profile fails one of these, and research
spools are refused.

## Spool Management

All harnesses integrate seamlessly with Spindle's spool management:

```python
# List all spools (mixed harnesses)
spools()

# Filter by harness using tags
spool_search("codex")  # All Codex spools (auto-tagged)

# Dashboard shows both
spool_dashboard()

# Wait for completion (any harness)
spin_wait("id1,id2,id3")
```

Non-default harness spools are automatically tagged with their harness name ("codex", "gemini", "kimi") for easy filtering.

### Observed models

Read `observed_model` in `spools()`, `spindle spools` or `spool_info(id)`.
The value is a harness report. A provider can route a request internally
without exposing the underlying model. Spindle stores the observation once
at finalization, including on failures when evidence is available.

- Codex reports the model in the [rollout for this turn](CODEX_SETUP.md#session-continuity).
- Claude Code uses the last main assistant message's `message.model`.
  Spindle ignores replay and subagent messages. It can also use a single
  model in result `modelUsage` or the harness's `system/init` model.
- Gemini reports usage in `stats.models`. Spindle uses a single main model
  or a sole model when roles are unavailable.
- Antigravity reports `init.model` at startup.
- Kimi Code's captured prompt stream has no reliable model identifier.

Unknown is JSON `null` or `unknown` in `spindle spools --human`. Listings
read saved observations, including for archived records. They do not search
session history or backfill old spools. Launch selection, retries and the
`spin`, `respin`, `wait` and `unspool` results are unchanged.

## Concurrency Limits

**All harnesses share the same concurrency limit:** 15 spools maximum.

This prevents resource exhaustion regardless of which harness you use:

```python
# Mix of harnesses, max 15 total
spin("Task 1", harness="claude-code", working_dir="/project", wait=False)  # 1/15
spin("Task 2", harness="codex", working_dir="/app", wait=False)  # 2/15
spin("Task 3", harness="gemini", working_dir="/app", wait=False)  # 3/15
spin("Task 4", harness="kimi", working_dir="/app", wait=False)  # 4/15
# ... up to 15 total
```

If you hit the limit:
```
Error: At concurrency limit (15/15). Wait for spools to complete or kill some.
```

Use `spools()` to check status or `spin_drop(spool_id)` to cancel running work.

## Troubleshooting

### Harness Not Found

**Error:** `"codex: command not found"` or `"gemini: command not found"` or `"kimi: command not found"`

**Solution:** Install the CLI:
```bash
npm i -g @openai/codex       # For Codex
npm i -g @google/gemini-cli  # For Gemini
# For Kimi Code 2.x: follow https://moonshotai.github.io/kimi-code/
```

### Authentication Issues

**Claude Code:**
```bash
claude --version  # Verify installation
claude login      # Authenticate
```

**Codex:**
```bash
codex --version   # Verify installation
codex             # Run interactively to authenticate (requires ChatGPT Plus/Pro)
```

**Gemini:**
```bash
gemini --version  # Verify installation
gemini            # Run interactively, select "Login with Google"
# Or set GEMINI_API_KEY environment variable
```

**Kimi:**
```bash
~/.kimi-code/bin/kimi --version  # Verify installation
~/.kimi-code/bin/kimi login      # Authenticate
# Subscription configuration: ~/.kimi-code/config.toml
```

### Sandbox Errors (Codex)

**Error:** every shell command in a codex spool fails with
```
bwrap: execvp codex-linux-sandbox: No such file or directory
```

**Cause:** codex materializes its sandbox helper as a symlink under
`$CODEX_HOME/tmp/arg0/` at startup and prepends that directory to PATH. If `~/.codex` is
not writable, the helper is never created and every sandboxed command fails to exec. Codex
only warns (`WARNING: proceeding, even though we could not update PATH`) and then proceeds,
so the spool runs but can do nothing. This fails closed, not open — no command escapes the
sandbox — but the spool is useless.

**Solution:** make `~/.codex` writable for the process running codex. Anything wrapping
codex in its own sandbox must bind `~/.codex` read-write (spindle's `_codex_bwrap_wrap`
does). Note codex refuses to create the helper when `CODEX_HOME` is under a temp dir
(`Refusing to create helper binaries under temporary dir "/tmp"`).

**Error:** a restrictive codex spool was refused with a `REFUSED: codex sandbox is not
enforcing …` error.

**Cause:** the enforcement probe found that the resolved codex does not actually block writes
under `--sandbox` (or, for a research spool, does not apply the research permissions
profile; the message names it), so spindle refused to launch rather than run the spool
unsandboxed. Check what was resolved and why:
```bash
spindle unspool <spool_id>   # the record carries codex_bin, codex_version, and sandbox_error
```
Fix the codex install (or point PATH at a codex that enforces) and re-spin, or use
`permission=full` to run intentionally without a sandbox. The probe fails closed, so an
inconclusive probe (codex missing, `codex sandbox` erroring, a timeout) also refuses.

**Error:** a shard codex spool was refused with `REFUSED: codex's sandbox cannot start inside
shard <worktree> (<reason>)`.

**Cause:** codex's sandbox could not start inside Spindle's bwrap wrapper, so every command
the agent ran would have failed. The reason is the sandbox's own error, usually `bwrap: Can't
mkdir <path>: Read-only file system`, naming a mount point codex needed under a path the
wrapper keeps read-only, which means codex needed to write somewhere the wrapper does not
bind. One known case is a `$TMPDIR` outside
`/tmp`: codex keeps its mount bookkeeping there (`failed to create synthetic bubblewrap
mount registry …`), so unset `TMPDIR` or point it under `/tmp` for the Spindle service.
Otherwise report it with the spool's `error`. A refused new shard is kept for inspection,
like any failed spool's shard.

### Wrong Harness Used

If you get unexpected behavior, verify the harness:

```python
# Check spool metadata: the record's "harness" field
spool_info(spool_id)
```

Harness defaults to "claude-code" if not specified.

### Session Continuity Failures

If `respin()` fails:

1. **Check the session exists:** `spool_info(original_spool_id)` shows the record's
   `session_id`

2. **Verify harness:** the same record's `harness` field (absent means `claude-code`)

3. **Claude Code:** An unavailable or expired upstream session terminates the respin with
   the provider error; use the saved transcript to reconstruct context manually in a new
   conversation
4. **Codex:** Session ID must be valid from previous `codex exec --json` output
5. **Gemini:** Uses `gemini --resume <session_id>`
6. **Kimi:** Uses the CLI-returned session ID from spool metadata

## Future Enhancements

Planned improvements to the harness system:

- [ ] Add Horizon harness for specialized perspectives
- [ ] Automatic harness selection based on task complexity
- [ ] Cost tracking per harness
- [ ] Lodged profiles on base harnesses other than Claude Code
- [ ] Provider auto-detection for Horizon models

## Best Practices

1. **Default to Claude for complex work** - Better reasoning and code understanding
2. **Use Codex or Gemini for quick tasks** - Simple edits and lookups
3. **Use Gemini for budget work** - Generous free tier with Google account
4. **Use Kimi for reasoning** - Thinking mode
5. **Always specify working_dir** - Required for every harness
6. **Use tags to organize** - Tag by harness, task type, or project
7. **Monitor with spool_dashboard()** - Track mixed harness workloads
8. **Test on your chosen harness** - Validate that tasks work as expected

## Examples

### Mixed Harness Workflow

```python
# Complex analysis with Claude
analysis_id = spin(
    "Analyze the caching strategy and recommend improvements", permission="readonly", wait=False, working_dir="/project"
)

# Quick prototype with Codex
prototype_id = spin(
    "Create a basic LRU cache implementation", harness="codex", working_dir="/path/to/project", wait=False
)

# Quick research with Gemini
research_id = spin(
    "What caching libraries exist for Python? Summarize the top 3.",
    harness="gemini",
    working_dir="/path/to/project",
    model="flash",
    wait=False,
)

# Deep reasoning with Kimi
review_id = spin(
    "Review the LRU cache for edge cases and thread safety issues",
    harness="kimi",
    working_dir="/path/to/project",
    model="thinking",
    wait=False,
)

# Wait for all
results = spin_wait(f"{analysis_id},{prototype_id},{research_id},{review_id}", mode="gather")

# Continue with Claude based on analysis
implementation = respin(analysis_id, "Implement your recommendation using the prototype as a starting point")
```

### Parallel Quick Edits

```python
import json

# Launch 10 quick fixes with Codex
tasks = [
    "Add type hints to utils.py",
    "Add docstrings to helpers.py",
    "Format code in main.py",
    # ... more quick tasks
]

spool_ids = [spin(task, harness="codex", working_dir="/app", wait=False) for task in tasks]

# Process one completion at a time, always dropping IDs already returned
remaining = spool_ids
while remaining:
    completion = json.loads(spin_wait(",".join(remaining), mode="yield"))
    print(f"Completed: {completion.get('result', completion.get('error'))}")
    remaining = completion.get("remaining", [])
```

### Fallback Strategy

```python
# Try fast harness first and inspect its terminal status
completion = spin("Implement user authentication", harness="codex", working_dir="/app", timeout=60)

# If it fails or times out, use Claude
if completion["status"] in {"error", "timeout"}:
    completion = spin(
        "Implement user authentication with proper error handling and tests",
        working_dir="/app",
        permission="shard",
    )
```

## See Also

- [docs/CODEX_SETUP.md](CODEX_SETUP.md) - Detailed Codex installation and configuration
- [CODEX_HARNESS.md](../CODEX_HARNESS.md) - Codex harness implementation details
- [README.md](../README.md) - Main Spindle documentation
