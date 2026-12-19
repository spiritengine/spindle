# Changelog

## 2026-12-18 — Built-in model refresh

- On fresh Codex spins, `astra` now selects `gpt-6.3-astra`. Pin this release
  with `6.3` or `6.3-astra`, or keep 6.2 with `6.2` or `6.2-astra`.
  The default, `sol` and `codex` stay on 6.2 Sol. Removed the `5` and `5-mini`
  shortcuts after API shutdown. Full model IDs still pass through.
- Gemini adds `helium` for `gemini-helium` and `4-helium` for `gemini-4-helium`.
  The default remains 3.1 Pro Preview. Documented Google's redirects for Argon,
  2.5 Pro and 2.5 Flash without changing the IDs Spindle sends.
- Claude and Kimi Code keep their aliases and defaults. K3 and K3 256K are
  retiring. See the [December audit](docs/MODEL_REFRESH_2026_12_18.md).

## 2.0.0

The MCP `spin` tool now waits for its agent and hands back the result. Every
launch is owned by a durable per-spool process that survives the caller and
the service. Finished spools are kept instead of being deleted after a day,
and settled spools move to an archive after a week without changes so launch
checks stay fast. `spindle reap` reads saved output and tool calls from both
live and archived spools. Codex spools are held to their permission tier.
Linux is the supported platform.

### Upgrading

- Install when no spools are running, then restart the service straight away
  (`spindle reload`, or `systemctl --user restart spindle`). Spindle 2.0's
  store maintenance starts moving settled spools into `spools/archive/`. A
  service still running older code cannot see them there:
  it answers `Unknown spool_id` for an archived spool, and while records are
  moving it can briefly refuse launches as an unhealthy store or a full queue.
  Nothing is lost, and the restart ends it. Spools an older version launched
  are not migrated while they run.
- MCP callers that bound `spin`'s or `respin`'s return value as the spool ID
  must pass `wait=False`, which returns the bare ID exactly as before, or read
  `spool_id` from the returned object. `spin_wait` callers that parsed whole
  gather bodies should call `unspool(id)` when a body is replaced by a
  breadcrumb. Existing `spindle spin` and `spindle wait` callers keep their
  previous output and wait behavior.
- Python 3.11 or later. On Linux, use a CPython whose `os` module has
  `pidfd_open` (README, Requirements).
- Linux is the supported platform, natively or under WSL2. macOS has not been
  tested extensively; reports and contributions are welcome. Windows is not
  supported.
- The MCP server config needs `"args": ["serve"]`. The README used to show
  `{"command": "spindle"}` alone, which prints the usage text to stdout, where
  the client expects the protocol, so the server never connected.
- Finished spools are no longer deleted. To keep the old behavior, set
  `SPINDLE_SPOOL_RETENTION_HOURS=24`.
- Scripts that read `~/.spindle/spools/*.json` directly will not see archived
  spools, which live under `spools/archive/<id>/`. Use
  `spindle spools --include-archived`, `spools(include_archived=True)`, or
  any lookup by ID, all of which find them.
- Codex spools no longer escape their sandbox through the operator's approval
  settings. A `careful` Codex spool outside a shard can no longer commit; use
  `careful+shard`. See Changed.
- The built-in `kimi` harness requires Kimi Code CLI 2.x and a Kimi Code
  subscription login. Install it, then run `kimi login`. Saved Kimi 1.x spools
  remain readable; start a fresh spin in 2.x to continue work from a 1.x
  session. The 1.x pins `k2.5`, `k2.6`, `k2.7` and `k2.7-code`, and full
  `moonshot-ai/*` IDs, are refused before launch. Choose a Kimi Code
  subscription model explicitly. See [Kimi Code 2.x](docs/KIMI_CODE_2.md).
- If you ran the 1.2.0 wheel from PyPI: it was built on 2026-07-24 from an
  untagged tree. Two entries listed under 1.2.0 below first shipped in this
  release: the `opus-5` alias and Kimi's bwrap containment. A third, the
  authlib warning filter, did ship in 1.2.0 but stopped working with authlib
  1.7; this release fixes it. The 1.2.0 wheel also shipped, without listing
  them: lodged profiles (credited to 1.1.0 below, whose wheel did not contain
  them), the `research` tiers, `careful` as an alias of classifier-vetted
  `auto`, the behavioral Codex sandbox probe, `unspool` budgeting and paging,
  the Fable safety-gate state, drain-first reload, default-branch detection for
  shards, `SPINDLE_SHARD_WRITABLE_BINDS`, the `spindle spin --harness` flag,
  Kimi K3 as the Kimi default, and `gpt-5.6-sol` as the Codex default.

### Changed

- MCP `spin` and `respin` block until the spool finishes and return one JSON
  object, `{"spool_id", "status", "result"}`, in both the text content and
  `structuredContent`. `wait=False` restores the old behavior exactly: bare ID
  text, `structuredContent={"result": id}`, no notification. The old default
  had no completion path in Claude Code: a detached launch left nothing for the
  client to deliver, and an agent that ended its turn was never woken. Now a
  headless client waits in-band, and interactive Claude Code moves the call to
  a background task after its auto-background threshold and delivers a task
  notification when it returns. Successful bodies use `unspool`'s head/tail
  budget and carry its full/page/export breadcrumbs; terminal failures carry
  `status="error"`, `"timeout"` or `"abandoned"` and the rendered failure text;
  pre-launch errors keep their old string. Optional `wait_timeout` bounds only
  the wait and never kills the spool; when it expires the reply carries the ID,
  the current status and `wait_timed_out=true`, or the terminal result if the
  spool finished meanwhile. One shared waiter serves `spin`, `respin` and both
  `spin_wait` modes: it polls every three seconds, sends monotonic progress
  every thirty seconds so the client's idle timer resets, releases its thread
  between polls, and retires itself when the client is gone instead of polling
  forever. Cancelling or losing a wait never stops, drops or orphans its spool.
  The CLI (`spindle spin`, `spindle wait`) and the synchronous Python helpers
  behave exactly as before, because other tools call them with short
  subprocess timeouts and parse the ID.
- MCP `spin_wait` results use the same 50,000-character budget as `unspool`.
  Yield truncates an oversized result with retrieval instructions; gather
  bounds the whole response and replaces bodies that do not fit with an
  explicit `unspool("id")` breadcrumb instead of failing the whole reply. The
  `spindle wait` CLI keeps complete output.
- MCP `spools()` adds `tags`, `working_dir` and `harness` to each record, so a
  blocking spin can be found while it is pending by the unique tag its caller
  chose. The `spindle spools` CLI keeps its row fields and lists live spools
  by default. Use `--include-archived` to include the archive.
- Finished spool records are kept until removed. 1.2.0 deleted finished
  records, with their captures, 24 hours after creation, so a fix-and-review
  cycle that stayed open for a few days lost the session it meant to `respin`.
  `SPINDLE_SPOOL_RETENTION_HOURS` sets an optional limit in hours; a value
  that is not a positive number logs a warning and keeps everything. Spools
  still running, holding a preserved shard or owing cleanup are kept whatever
  the limit. Expiring an owner episode or a pre-episode record with a valid
  owner identity removes its saved transcript. Unowned legacy and orphan
  transcripts stay in the store (see Known issues).
- Tools that report a missing spool with `Unknown spool_id` keep that prefix.
  `Error: Unknown spool_id 'x': no record exists; ...` names the retention limit when one is set, or says none is set and that
  older versions deleted records after 24 hours. `respin` does the same for
  `No spool found for handle`. Reap reports its own structured diagnostics,
  including `empty_store` and `unknown_spool`.
- Codex containment. Every restrictive tier (`readonly`, `manual`, `careful`,
  the research tiers, `careful+shard`, and `shard` through MCP) pins
  `-c approval_policy=never`, so a command the sandbox denies stays denied even
  when `~/.codex/config.toml` auto-approves escalations; before, such a command
  escalated and ran outside the sandbox. Full-access launches are not pinned:
  they have no sandbox to leave, and the operator's own policy applies as for a
  hand-run codex. Consequences: a `readonly` Codex spool has no network, so
  `skein` fails inside it; a `careful` Codex spool outside a shard keeps the
  workspace's `.git` read-only and cannot commit (use `careful+shard`); and a
  restrictive-tier Codex shard spool refuses to start when `$TMPDIR` is outside
  `/tmp`, where codex keeps its mount registry.
- Codex research spools run under a permissions profile of their own,
  `spindle-research-<id>`, named per launch so nothing in `config.toml` can
  widen it: the filesystem is read-only except a `file:` or `dir:` target's
  directory, the network is on (`skein` and `curl` work), and approval is
  `never`. `/tmp` is not writable to them. A probe checks that codex honors
  the profile, including, on Linux, that its sandbox mounts nothing writable
  beyond the target, and research spools are refused if it does not. A
  non-shard research spool with a `file:` or `dir:` target used to be able to
  write its whole working directory. A Codex research shard no longer gets
  commit and tender instructions, since nothing in its worktree is writable to
  it.
- Codex shard spools are granted the worktree and exactly the git paths a
  commit writes, never the main repository's `.git`, and their writable roots
  are pinned to that list. codex's sandbox used to fail to start on every
  command in a shard, so every command ran through escalation. Before each
  restrictive-tier shard launch, a no-model `codex sandbox` probe runs through
  the same wrapper and settings, about one to two seconds; if codex's sandbox
  cannot start there, the spool is refused with the reason and recorded as an
  error, with the shard kept.
- A running Spindle service refreshes the Codex version it records on spools
  and rechecks sandbox enforcement after an in-place CLI upgrade or downgrade.
  The caches track the resolved launcher and its npm manifest when available.
  A failed version lookup is retried on the next call.
- The built-in Kimi harness uses Kimi Code's stream JSON and resumes by the
  session ID returned by Code. The default is K3.1 Pro; `latest` and
  `thinking` select it too. `highspeed` selects K3.1 Pro Highspeed, and
  `code` selects K2.8 Preview. Model capabilities in Kimi Code's configuration
  enable thinking. Spindle validates the local subscription model mapping
  before launch.
- Python 3.10 is no longer supported; `requires-python` is `>=3.11` and CI
  runs 3.11 through 3.14. Ruff is pinned to 0.16.3 in the dev extra, both CI
  jobs and the pre-push hook, so a format check cannot pass locally and fail
  in CI.
- Linux is the supported platform. The process owner proves custody with PID
  namespace identity, `/proc` start times, pidfds, a child subreaper and
  `PDEATHSIG`. The package classifiers say Linux and macOS instead of OS
  Independent; the launchd code paths remain but have not been tested
  extensively.
- Claude spools run under the stream driver by default
  (`spindle_claude_driver.py`, `--input-format stream-json`), which is what
  makes lifecycle telemetry and the parked-turn detector possible.
  `SPINDLE_CLAUDE_STREAM_DRIVER=0` selects the legacy one-shot path.
- The per-spool owner, its watchdog and the store supervisor no longer import
  the MCP server stack (fastmcp, starlette, anyio). An owner now becomes ready
  in under a second instead of about three.
- Agent-facing text. The descriptions of `spin`, `respin`, `spin_wait`,
  `unspool`, `triage` and `shard_merge` lead with their calling contract in
  the first two lines, which is the part Claude Code shows when it truncates:
  `spin_wait` takes one comma-separated string and `yield` returns
  `remaining`; `unspool` reads any spool's saved result; `triage` is detached;
  `shard_merge` lands on the branch the main checkout has checked out. The
  server sends a two-sentence instructions string with the blocking default
  and the fan-out rule.
- A stateless MCP reply sent after the client disconnected is treated as the
  end of that request rather than a server crash (the SDK logged "Stateless
  session crashed" for every abandoned wait).

### Added

- `spindle reap` and MCP `spool_reap` browse saved captures and read prompts,
  model messages, tool calls, tool results, raw events and final output.
  Text is the default; JSON is available for scripts. Collection selectors
  support Python indexes and slices, and a session view includes matching
  saved runs across live and archived records.
- A durable per-spool logical owner (`spindle_owner.py`) under a packaged
  watchdog (`spindle/owner_watchdog.py`) and a per-store supervisor
  (`spindle_supervisor.py`). Each launch reserves a monotonic owner generation,
  binds an exact lock inode, records the owner's PID namespace and start time,
  and publishes stop requests and receipts through a durable mailbox. Dead
  owners are classified by evidence, never by PID reuse; a crashed owner's
  descendants are contained and reaped by the watchdog before any terminal is
  written; a crash before cleanup proof settles as `indeterminate` instead of
  being guessed. Supervisors negotiate by capability range, so a newer service
  can read an older store, but a live pre-episode owner is not migrated in
  place. The design record is DECISIONS.md.
- The spool archive. A finished spool that owes nothing and has not changed for
  a week moves, with its captures and owner files, into
  `spools/archive/<id>/`; transcripts stay where they are. Launch and
  supervision checks read only the live store, so they no longer
  grow with history: with 1,500 finished records, the checks a spin
  reservation runs took about 3.6 seconds and now take a few milliseconds once
  those records are archived, or about 0.8 seconds with a week of recent
  records still live. Every tool that takes a spool ID finds an archived spool
  and answers as before. `shard_merge` and `shard_abandon` can refuse a request
  from the archived record. They restore the spool when they need to check
  ownership or change it. `spindle repair --attest-dead` restores the spool
  before evaluating its record. `spools()` lists the live store, and
  `spools(include_archived=True)` or `spindle spools --include-archived` adds
  the archive. `spool_search`, `spool_grep`, `spool_results`, `spool_stats` and
  `spool_export("all")` include archived spools; `spool_dashboard` stays a view
  of current activity. Store maintenance moves up to 25 records per CLI command
  and the idle supervisor a few at a time, so an existing store migrates
  gradually. A move is crash-safe without a journal: one complete copy is
  published at every instant, and the next pass finishes an interrupted one.
  `spindle doctor` reports the archived count beside the live one.
- `spindle repair <spool_id> --attest-dead` and the `spindle_repair` MCP tool
  settle a spool whose owner and watchdog are both dead without cleanup proof.
  Doctor lists repairable spools as warnings with the command; an unforced
  reload refuses with the spool ID instead of waiting forever.
- A provider-neutral lifecycle reducer with a crash-atomic snapshot
  (`spindle/lifecycle.py`) and observational Claude lifecycle telemetry, so a
  spool's connection state and last activity are visible without reading the
  capture. `spindle peek` shows the provider state when the capture is empty.
- Parked-turn detection for headless Claude. A spool whose agent backgrounds a
  job and ends its turn used to be recorded `complete` with the waiting stub as
  its answer, and `respin --resume` replayed a stale task notification the
  model rightly distrusted. Such a turn is now `status="error"`,
  `error_kind="headless_background_wait"`, with the stub and task IDs
  preserved; `respin` rebuilds a fresh session from the sanitized transcript
  with those tasks abandoned, and `respin(rebuild=True)` forces that path for
  a legacy spool.
- `spindle doctor` warns when an installed package record for this code
  carries a different version than the code itself, such as an editable
  install made before a version bump, and prints the reinstall command.
- Claude adds the `fable-5.1`, `fable-5.2`, `opus-5.5`, `sonnet-5`,
  `sonnet-5.5` and `haiku-5.5` pins. Earlier pins remain available, including
  `opus-5`, which first ships in 2.0. The CLI owns rolling aliases and
  Spindle still defaults to `sonnet`.
- Codex adds `reserve`, `6` / `6-astra`, `6-sol`, `6-luna`,
  `astra` / `6.2` / `6.2-astra` (6.2 Astra), `6.2-sol`, `6.1-sol` and
  `6.1-terra`. `luna` moves to 6 Luna and `terra` to 6.1 Terra
  (Codex 0.159.0 or later). `sol`, `codex`, and the default select 6.2 Sol.
  Confirmed retired pins `5.1-codex-max`, `5.1-codex-mini`, `codex-mini` and
  `4.1-nano` were removed. The `5.5` and `5.5-pro` pins remain available.
- Gemini adds `carbon`, `neon`, `hydrogen`, `argon` and their `4-` aliases.
  The default and Pro aliases select 3.1 Pro Preview, and `flash` and `video`
  select 3.8 Flash. For native video input, put `@clip.mp4` in the prompt with
  the clip in `working_dir` (docs/GEMINI_VIDEO.md).
- Harness discovery shows lodged profiles' existing `model_aliases` as
  `models`. See the [model refresh report](docs/MODEL_REFRESH_2026_11_19.md)
  for the evidence and account-specific catalog limits.
- Kimi launches run inside Spindle's bwrap boundary except for `full`
  without shard intent. Contained launches have a read-only root, private
  `/tmp`, hidden filesystem-path `/run` sockets and an explicit write set.
  Missing bwrap refuses before a slot is reserved. Kimi state writes are
  limited to the paths Code needs. The relay cleans up its own session locks
  when stopping, and subsequent launches can recover locks left by dead relays.
- Spool records are written with fsync and atomic replace, and the README
  states the supported spool storage: a persistent local filesystem, not NFS,
  SMB, FUSE, overlay or tmpfs.
- Codex sandbox refusals and spool reservations are durable and
  collision-safe: a refused restrictive spool keeps its record through I/O
  errors, two launches cannot claim one ID, and a full-access respin reserves
  before preparation.

### Fixed

- The MCP `triage` tool raised `TypeError` on every call since 2026-01-01: it
  passed one argument too few when the launch function gained an `env`
  parameter. It now launches its detached spool and returns the ID.
- CLI, stdio MCP, and HTTP MCP launches and respins use the same optional
  `$SPINDLE_HOME/env` (default `~/.spindle/env`). File values override
  inherited variables and supply `${VAR}` substitutions for lodged profiles.
  Explicit per-spin `env` values override the final child environment.
  Spindle keeps file-derived values out of spool records.
- A JSON `spool_export` without `output_path` wrote `export.json` into the
  spool store instead of `~/.spindle/`, where its docstring said it would go,
  and every scan then read that list as a spool record: every CLI command, and
  the service at start, failed with `AttributeError: 'list' object has no
  attribute 'get'` until the file was removed. The default export, JSON or
  Markdown, now goes to `~/.spindle/export.<format>` (or `$SPINDLE_HOME`). A
  JSON file in the store that is not an object is no longer read as a record:
  maintenance scans and ordinary lookups such as `unspool` skip it, and each
  process logs its path once. (`spin_wait` and single-spool grep still error
  if you name such a file as a spool ID.) Old exports can be moved out.
- Running spool owners accumulated zombie processes. Every process the agent
  left behind (a shell's `cmd &`, a finished git or python child) became a
  zombie under the owner until the spool ended; long-running spools left
  hundreds. The owner now reaps them while the spool runs, without taking the
  provider's own exit status.
- Each running spool's owner used a large share of a core: it polled fifty
  times a second and rescanned the whole output capture on every pass. It now
  wakes on provider exit or watchdog loss and otherwise polls ten times a
  second, and rescans a capture only when it changes. An idle owner went from
  about 4 percent of a core to about 1, and one watching an unchanged 5 MB
  capture from about a third of a core to under 1 percent.
- The store supervisor re-read, re-checked and re-probed every record in the
  store on every pass, half a second apart, while any spool ran, so its cost
  grew with history. It now remembers finished records that owe nothing and
  skips them until their file changes: at 1,500 finished records a pass went
  from 0.46 to 0.035 seconds while work runs, and from 1.5 to 0.056 seconds
  idle.
- `model="fable"` follows the Claude CLI's rolling alias. Fable safety-gate
  attribution recognizes the `claude-fable-*` family.
- Kimi Code errors, nonzero exits, missing answers, and unavailable exit
  status no longer produce a successful new spool.
- Codex spools pass `--skip-git-repo-check`, so `spindle doctor --smoke`'s
  temporary directory, and any scratch directory, can run. codex refused to
  start outside a trusted repository, which made the Codex smoke fail on every
  machine. Adopted from PR #1.
- Importing spindle drops every authlib deprecation warning raised while
  fastmcp loads, not one message: authlib 1.7 added a second warning that put
  two stderr lines ahead of every CLI command on a fresh install.
- The strict loaders for owner artifacts refuse JSON nested more than 256
  levels deep on every interpreter. On Python 3.14 with a large thread stack,
  a deeply nested record used to parse instead of being refused.
- Terminal output written after a spool's deadline no longer suppresses its
  timeout, deadlines are frozen before launch and preserved across replay, and
  malformed control receipts are isolated instead of poisoning the mailbox.
- Recovery publishes the outcome of a dead launcher reservation promptly and
  frees its slot. When the launcher requested a shard, discovery remains an
  outstanding duty until a late worktree is attached and preserved or a
  post-settle check confirms its absence. Retention and archival leave the
  record live while that duty remains open.
- The orphaned-lock sweep removed a lock file without holding it, so a process
  that had opened the file just before could hold a lock that excluded nobody.
  The sweep now removes a lock only while holding it, and a locker re-checks
  after locking that it holds the file the path names.
- `spindle doctor` no longer reports the `spindle` on `PATH` as a different
  install when it is a pyenv shim, whether doctor is run by absolute path (as
  the systemd unit does) or with `python -m spindle`.
- CLI help: `spindle spin --harness` lists lodged profiles, `--allowed-tools`
  says it applies to Claude Code and lodged profiles only, `--system-prompt`
  says codex ignores it, and `install-service --home` names the store it
  actually keeps by default.
- Documentation. The README's install section leads with `uv tool install
  spindle-mcp` and gives a working MCP server config with `claude mcp add`
  (from PR #7). The package's Homepage, Repository and Issues links point at
  github.com/spiritengine/spindle; the old links returned 404. CODEX_SETUP no
  longer describes the Landlock-era bypass mode, and documents the argv Spindle
  passes and the shard model. CONTRIBUTING says which interpreters run the test
  suite and how to keep it away from a live store. The example service files
  describe what the managed-by marker does: an existing file is replaced only
  with `--force`, and always backed up first.

### Known issues

- A Codex command that matches a saved `prefix_rule(..., decision="allow")`
  in `$CODEX_HOME/rules/` runs outside codex's sandbox at every tier, even with
  approval `never`. Outside a shard nothing bounds it; inside a shard Spindle's
  bwrap wrapper still does (docs/CODEX_SETUP.md, Saved allow rules).
- Claude and Codex shard spools can move any branch, the base branch
  included, because the whole `refs/heads` directory is writable to them so
  that a commit can update the shard's own branch. Check `git log` on the base
  branch before merging a shard. Kimi is not affected.
- Claude research spools get a tool allowlist, but nothing confines their
  writes to the research target: `curl -o` can write any path, and `Write` and
  `Edit` are not limited to it. Codex research spools are confined (see
  Changed).
- Claude and Codex shard spools can write `~/.spindle`, which holds the spool
  store, along with the other home configuration directories their sandbox
  binds writable (`~/.claude`, `~/.config`, `~/.cache` and a few more).
- A Claude spool whose tool calls were refused by its permission tier is
  recorded `complete`, even when its final turn asks for approval; the
  refusals are not surfaced.
- Unowned legacy and orphan transcripts in `spools/transcripts/` are kept
  indefinitely. Retention removes a saved transcript when it expires an owner
  episode or a pre-episode record with a valid owner identity. The store's
  `supervisor.log` is never rotated. These files can account for most of a
  busy store's disk use. A record whose `created_at` carries a timezone is never
  deleted by a retention limit.
- An output capture that ends partway through a multi-byte character, which
  a reader can see while the provider is mid-write, or non-UTF-8 bytes in
  Gemini's stderr, raise `UnicodeDecodeError` inside the owner; the watchdog
  then records the spool as an owner crash.
- `shard_merge` merges into whatever branch the main checkout has checked out,
  but its reply names the shard's recorded base branch.
- A Claude spool whose agent uses background sub-tasks can have its result
  replaced by a later short turn, such as a reply to a completion notice; the
  earlier answer is only in the capture.
- A harness that exits 0 with no output is reported as
  `Process exited with no output`, with no diagnostic saved.
- Cancelling a spool through the service can leave one zombie process under
  the service.
- Spools have not been run on macOS since the process owner was rewritten,
  and the owner uses Linux process facilities (`/proc`, `prctl`); if a spin
  fails there, please report it.

## 1.2.0

Published to PyPI 2026-07-24 from an untagged tree; see Upgrading in 2.0.0
for entries below that shipped later.

Release-readiness pass: an installed spindle can now be identified, diagnosed,
and run alongside another install without confusing the two.

### Added

- Claude Opus 5 model selection via `model="opus-5"`, resolved to the canonical
  `claude-opus-5` model ID and advertised by `spin_harnesses`.
- `spindle doctor` — one command that reports the CLI's version and path,
  whether the service answering the port is *this* install, whether the spool
  store is writable, which harness CLIs are on PATH (with versions), and whether
  git/bwrap are available for shards. `--smoke` spawns one harmless read-only
  headless spool per harness (claude-code and codex, the two with an enforced
  read-only tier) and checks the answer comes back. `--json` for machines.
  Exits 1 when a check fails.
- `spindle --version`.
- Identity fields on `GET /health`: `version`, `package`, `pid`, `python`,
  `spool_dir`, `port`.
- `SPINDLE_PORT` and `SPINDLE_HOST`, honored by `serve`, `status`, and `doctor`.
- `install-service --name/--port/--home`, so a second install can run its own
  service alongside an existing one.
- `python -m spindle` entry point.
- README sections for the command line, running as a service, the environment
  variables, and running two installs on one machine.

### Fixed

- Kimi no longer runs auto-approved headless tools against the entire host for
  ordinary spools. Every launch except `full` without shard intent now runs
  inside Spindle's own bwrap boundary with a read-only root, private `/tmp`,
  hidden filesystem-path `/run` sockets, isolated host process/IPC state, and an
  explicit write set; the shared network still exposes localhost and abstract
  Unix sockets. Missing bwrap refuses before reserving a slot or creating a
  shard. Spool records store the actual
  boundary, and respins and retries preserve the shard/research boundary without
  accepting substituted paths. External Git metadata is never writable, so Kimi
  leaves shard changes uncommitted for the caller to inspect and commit before
  `shard_merge`. Shard intent always stays contained; `full` without a shard is
  the explicit uncontained mode.
- `spindle spin --harness <name>` now resolves the same names the `spin` MCP
  tool does. A lodged profile name used to fall through to plain Claude Code
  with none of the profile's model, endpoint, or extra arguments applied, and an
  unknown name used to spawn a Claude Code spool instead of erroring.
- `spindle status` asked a hardcoded `127.0.0.1:8002` with `curl` and printed
  whatever answered, so a fresh install reported another install's service as
  its own. It now uses the resolved host/port, needs no `curl`, and says when
  the responding service is a different install or a skewed version.
- `install-service` writes a timestamped backup before replacing any existing
  service file, and refuses without `--force`. A regenerated unit is built from
  the command line, so hand-added directives are dropped by `--force` whether or
  not spindle wrote the file; and ownership cannot be inferred anyway, since the
  shape spindle generates is the shape users copy out of `examples/` and edit.
  Regeneration follows one rule on both platforms: an explicit argument beats
  what spindle recorded installing the service with, which beats the default.
  Without the middle term, re-running `install-service --name X --force` — which
  is what doctor's own remedies tell you to do — rebuilt the service from the
  command line alone, moving it off its port onto 8002 (colliding with the
  default install) and off its spool store onto `~/.spindle`, stranding every
  spool there.
- Spindle keeps its own record of what it installed each service with, in
  `$XDG_CONFIG_HOME/spindle/services/<name>.json`. Regeneration reads that,
  not the unit file. Reading settings back out of a systemd unit means
  reimplementing systemd's `Environment=` syntax — quoting, escapes, resets,
  and `%h`-style specifiers whose value depends on the service's runtime
  context and cannot be known from the file at all — and a value read slightly
  wrong is worse than one not read, because it is written straight back.
  A service file spindle has no record of is never regenerated from a guess:
  `install-service` stops and asks for the port and store explicitly, offering
  its best reading of the file as a hint to check rather than to trust.
- A launchd agent whose new plist fails to load is restored from its backup and
  reloaded, rather than leaving the machine with the old agent unloaded and a
  rejected plist in place.
- Generated units record `SPINDLE_SERVICE_NAME`, so the `spindle_reload` MCP
  tool restarts the unit its own service was installed as. It hardcoded
  `spindle.service`, so an agent calling it from a second install restarted the
  first one — interrupting that service's in-flight spools while leaving the
  caller's unreloaded.
- `spindle reload` refuses (rather than warning and proceeding) when the service
  it would restart uses a different spool store: a drain that cannot see the
  queue it promised to protect is worse than no drain. `--force` still restarts.
- `install-service` checks `systemctl daemon-reload` and `systemctl enable` exit
  codes instead of printing "Reloaded"/"Enabled" and exiting 0 underneath
  systemd's own error, and writes units to `$XDG_CONFIG_HOME/systemd/user` when
  that is set, rather than a hardcoded `~/.config` systemd may never read.
- Generated units quote their `Environment=` values and escape `%` and `\`. systemd
  splits an unquoted assignment on whitespace and expands `%` specifiers, so a
  `PATH` containing `/mnt/c/Program Files/...` (the WSL default) silently
  truncated at the space, and any `%` in a path made systemd drop the whole
  assignment and fall back to its minimal `PATH`. Both start cleanly and answer
  `/health`; only the spawned agents die. A value ending in a backslash escaped
  its own closing quote and dropped the assignment the same way. `ExecStart` and
  `SPINDLE_HOME` are quoted for the same reasons.
- The launchd plist XML-escapes every interpolated value. One `&` in a directory
  name produced a plist that would not parse, which launchd reports only by
  never starting the service. `install-service` now also checks `launchctl
  load`'s exit code instead of announcing success unconditionally.
- `spindle start`'s background fallback runs from the home directory. `-m` puts
  the working directory at the front of `sys.path`, so starting it from a
  spindle checkout served that checkout's code while the console script was the
  installed one — the exact confusion this release exists to remove.
- `spindle reload --name X` reads the port from that unit instead of assuming
  the default, so it no longer probes a different service (whose store happens
  to match) and reports the store check as clean.
- `spindle doctor` keeps checking the service's PATH when that service is
  confirmed to be this install but uses a different spool store — the gate was
  on the check's overall status, which switched the check off in exactly the
  two-install setup the README documents.
- `spindle doctor` treats an unrelated application answering the port as a
  warning, not a failure, and no longer accepts a response that reports a
  version but not which install it is.
- `spindle doctor --smoke --harness <typo>` fails instead of skipping and
  exiting 0 having smoked nothing; harness names are matched case-insensitively;
  a full spool queue is a skip, not a failure; and a hung smoke keeps its
  working directory rather than deleting it under a process that may be alive.
- `spindle doctor` reports when the running service cannot find a harness this
  shell can — a unit's `PATH` is baked at install time, and when it goes stale
  (a new node version relocates `codex`) the failure otherwise surfaces much
  later as a spool that dies at spawn. `/health` reports the service's `PATH`
  to make this checkable.
- `spindle reload` warns when the service it is restarting stores spools
  somewhere other than the store this command drains — the drain would report an
  idle queue while that service has agents mid-flight.
- The launchd log is named for the service, so two installs no longer interleave
  output in one `~/.spindle/spindle.log`.
- Generated units bake in `PATH` (de-duplicated, with non-existent entries
  dropped), `SPINDLE_PORT`, and `SPINDLE_HOME`. A systemd user unit otherwise
  starts with a minimal `PATH` and cannot find `claude`/`codex`/`gemini`.
- `spindle start`'s no-systemd fallback launches `python -m spindle` rather than
  executing the installed package's `__init__.py` as a loose script.
- The codex sandbox enforcement probe logged its *success* as a warning ("could
  not stat target"), so a clean install's first codex spin printed what looked
  like a failure. A blocked write — the outcome the probe wants — is now a debug
  line; a genuine stat error still warns. No change to the probe's verdict.
- Importing spindle no longer prints authlib's deprecation warning (three lines
  of stderr ahead of every CLI command's output).

### Changed

- The version has one source, `spindle/_version.py`; the wheel metadata reads it
  with setuptools' `attr:` directive, so package metadata, `--version`,
  `/health`, and `doctor` cannot disagree.
- Formatting is `ruff format`, which is what CI has always checked. CONTRIBUTING
  told contributors to run black, whose output CI rejects; the black config and
  dev dependency are gone.

## 1.1.0

Multi-harness support (Claude Code, Codex, Gemini, Kimi), lodged profiles,
permission profiles, shard isolation, and the spool query tools.
